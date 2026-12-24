"""Versioned daily industry labels and independently timestamped evidence."""
from collections import Counter
from datetime import date
from contextlib import closing
from pathlib import Path
import re
import sqlite3

import numpy as np
import pandas as pd

from .batch_io import batches
from .financial_evidence import canonical_symbol


LABEL = "industryID1"
NEW_COLUMNS = {"BasicChemicals", "BeautyCare", "Coal", "EnvironProtect", "Petroleum",
               "PowerEquip", "RetailTrade", "SocialServices", "TextileApparel"}


HISTORICAL_TICKERS = {"302132.SZ": "300114"}


def symbol_index(path, meter):
    from .batch_io import source_columns

    columns = ["secID"]
    if "ticker" in source_columns(path, meter):
        columns.append("ticker")
    found = {}
    ambiguous = set()
    for frame in batches(path, meter, columns=columns, strings=tuple(columns)):
        for value, *aliases in frame.itertuples(index=False, name=None):
            symbol = canonical_symbol(value)
            if not symbol:
                continue
            historical = HISTORICAL_TICKERS.get(symbol)
            tickers = {symbol[:6], *(str(alias).zfill(6) for alias in aliases if str(alias).isdigit())}
            if historical:
                tickers.add(historical)
            for ticker in tickers:
                if ticker in found and found[ticker] != symbol:
                    ambiguous.add(ticker)
                found[ticker] = symbol
        meter.check(len(found) * 350)
    return {ticker: symbol for ticker, symbol in found.items() if ticker not in ambiguous}, sorted(ambiguous)


def normalize_snapshot(raw, source, metadata, *, check_dummies=True):
    name = Path(source["path"]).name.split(".")[0]
    day = date.fromisoformat(name)
    stamps = pd.to_datetime(raw.tradeDate.astype("string"), format="%Y%m%d", errors="coerce")
    ticker = raw.ticker.astype("string").str.strip()
    ticker = ticker.where(ticker.str.fullmatch(r"[0-9]{1,6}")).str.zfill(6)
    symbol = ticker.map(metadata["industry_symbols"])
    label = raw[LABEL].astype("string").str.strip().replace("", pd.NA)
    new = raw[list(NEW_COLUMNS & set(raw))].notna().any(axis=1)
    if not check_dummies:
        new |= label.isin(NEW_COLUMNS)
    valid = stamps.eq(pd.Timestamp(day)) & symbol.notna() & label.notna()
    diagnostics = Counter(bad_dates=int((~stamps.eq(pd.Timestamp(day))).sum()),
                          ambiguous=int(ticker.isin(metadata["industry_ambiguous"]).sum()),
                          unmapped=int((symbol.isna() & ~ticker.isin(metadata["industry_ambiguous"])).sum()))
    if check_dummies:
        dummies = raw.drop(columns=["ticker", "tradeDate", LABEL])
        if dummies.empty or len(set(dummies)) != len(dummies.columns):
            raise ValueError("行业目录须有唯一的哑变量列")
        binary = (dummies.isna() | dummies.isin((0, 1))).all(axis=1)
        ones = dummies.eq(1)
        consistent = binary & ones.sum(axis=1).eq(1) & ones.idxmax(axis=1).eq(label).fillna(False)
        diagnostics["bad_dummies"] = int((~consistent).sum())
        valid &= consistent
    result = pd.DataFrame({"timestamp": stamps.dt.tz_localize("Asia/Shanghai").dt.tz_convert("UTC"),
                           "symbol": symbol.astype("string"), "source_ticker": ticker,
                           LABEL: label, "taxonomy": pd.Series("sw_legacy", index=raw.index, dtype="string").mask(new, "sw2021")})
    diagnostics["rows"] = len(raw)
    bad_symbols = set(symbol[~valid].dropna())
    if not check_dummies:
        excluded = metadata.get("industry_excluded", {}).get(name, ())
        valid &= ~symbol.isin(excluded)
    return result.loc[valid], diagnostics, bad_symbols


def snapshot_batches(source, metadata, meter, *, projected=False):
    columns = ["ticker", "tradeDate", LABEL, *metadata["industry_new_columns"]] if projected else None
    for frame in batches(source["path"], meter, columns, strings=("ticker", "tradeDate", LABEL)):
        meter.check(int(frame.memory_usage(deep=True).sum()) * 3)
        yield normalize_snapshot(frame, source, metadata, check_dummies=not projected)


def audited_snapshot(source, metadata, meter):
    """Validate one daily partition before making any of its keys usable."""
    parts, seen, excluded, counts = [], set(), set(), Counter()
    for part, diagnostics, bad_symbols in snapshot_batches(source, metadata, meter):
        counts.update(diagnostics)
        excluded.update(bad_symbols)
        duplicates = part.symbol.duplicated(keep=False) | part.symbol.isin(seen)
        excluded.update(part.symbol[duplicates])
        counts["duplicate_keys"] += int(duplicates.sum())
        seen.update(part.symbol)
        parts.append(part)
        meter.check(len(seen) * 350 + counts["rows"] * 384)
    if excluded:
        metadata["industry_excluded"][source["verified_partition_date"]] = sorted(excluded)
    if not parts:
        return None, counts
    data = pd.concat(parts, ignore_index=True)
    result = data.loc[~data.symbol.isin(excluded)]
    counts["published_rows"] = len(result)
    return result, counts


def preview_directory(folder, security_master, meter):
    from .local_data import Discovery
    index, ambiguous = symbol_index(security_master, meter)
    cursor = Discovery(Path(folder.strip().strip('"')).resolve(strict=True), meter.budget)
    try:
        while True:
            page = cursor.page(cancelled=meter.cancelled)
            if page["files"]:
                path = page["files"][0]["path"]
                break
            if not page["has_more"]:
                raise ValueError("目录里没有行业分片")
    finally:
        cursor.close()
    day = Path(path).name.split(".")[0]
    metadata = {"industry_symbols": index, "industry_ambiguous": ambiguous, "industry_excluded": {}}
    frame, counts = audited_snapshot({"path": path, "verified_partition_date": day}, metadata, meter)
    return {"file": path, "industry_quality": dict(counts),
            "taxonomies": sorted(frame.taxonomy.unique()) if frame is not None else [],
            "sample_only": True}


def add_evidence(db, path, meter):
    """Record exact availability and validity of independently sourced labels."""
    keys = ["symbol", "effective_date", "effective_until", "taxonomy", LABEL, "available_at", "revision", "reference"]
    db.execute("""CREATE TABLE evidence(symbol TEXT, starts TEXT, ends TEXT, taxonomy TEXT,
               label TEXT, available INTEGER, revision TEXT, reference TEXT,
               PRIMARY KEY(symbol, starts, available, taxonomy, label, revision, ends, reference)) WITHOUT ROWID""")
    for frame in batches(path, meter, keys, strings=keys):
        meter.check(int(frame.memory_usage(deep=True).sum()) * 3)
        for symbol, start, end, taxonomy, label, timestamp, revision, reference in frame[keys].itertuples(index=False, name=None):
            canonical = canonical_symbol(symbol)
            starts = date.fromisoformat(str(start))
            ends = date.fromisoformat(str(end))
            available = pd.Timestamp(timestamp)
            if (not canonical or starts > ends or pd.isna(available) or available.tzinfo is None
                    or not re.search(r"[T ]\d\d:\d\d", str(timestamp))
                    or any(pd.isna(x) or not str(x).strip() for x in (taxonomy, label, revision, reference))):
                raise ValueError("行业证据要求明确适用区间、分类版本、带时区发布时间和来源")
            values = (canonical, starts.isoformat(), ends.isoformat(), taxonomy, label,
                      available.value, revision, reference)
            db.execute("INSERT OR IGNORE INTO evidence VALUES (?,?,?,?,?,?,?,?)", values)
    db.commit()


def industry_settings(primary, record, config, job):
    mode = config.get("industry_mode", "strict")
    signal_time = config.get("signal_time", "15:00")
    if (not record.get("industry_profile") or primary.get("market", "").lower() != "cn"
            or pd.Timedelta(primary["frequency"]) != pd.Timedelta(days=1)
            or primary["asset_class"] != "equity"):
        raise ValueError("行业来源需要已验证格式的沪深日线和行业目录")
    if mode not in {"strict", "exploration"} or not isinstance(signal_time, str) or not re.fullmatch(
            r"(?:[01]\d|2[0-3]):[0-5]\d", signal_time):
        raise ValueError("行业对齐需要严格或探索模式，以及上海时间 HH:MM")
    if (job.get("research") or {}).get("version", 2) < 4 or job.get("engine") != "minermaster":
        raise ValueError("行业分组目前仅支持阶段隔离的 MinerMaster 任务")
    return {"industry_mode": mode, "signal_time": signal_time}


def categorical_fields(sources):
    return {alias for source in sources if source.get("industry_mode") for alias in source["fields"].values()}


def exploratory(sources):
    return any(source.get("industry_mode") == "exploration" for source in sources)


def attach(store, raw, record, config, meter, plan, materialize):
    from .evaluation import utc
    from .ingestion import read_batches
    alias = config["fields"][LABEL]
    available = record.get("industry_evidence")
    search = """SELECT DISTINCT starts,available,ends,taxonomy,label FROM evidence WHERE symbol=? AND starts<=?
                AND available<=? ORDER BY starts DESC, available DESC LIMIT 2"""
    # Midnight stamps in this daily source are trading dates. The explicitly configured
    # Shanghai signal clock, rather than the partition stamp, gates classification.
    zone = "Asia/Shanghai"
    clock_config = plan["industry_clock"]
    stamps = (raw.timestamp - pd.Timedelta(seconds=clock_config["bar_delay_seconds"])).dt.tz_convert(zone)
    distinct = stamps.drop_duplicates()
    days = stamps.map(dict(zip(distinct, distinct.dt.strftime("%Y-%m-%d"))))
    first, last = days.min(), days.max()
    mapping = config.get("symbol_map")
    master = record["industry_symbols"]

    def normalize(symbol):
        key = mapping.get(symbol) if mapping else symbol
        if not key:
            return None
        canonical = canonical_symbol(key)
        if canonical:
            mapped = master.get(canonical[:6])
            if mapped and mapped[-3:] == canonical[-3:]:
                return mapped
            return canonical
        return master.get(key.zfill(6)) if key.isdigit() else None
    symbols = {key: normalize(key) for key in plan["symbols"]}
    resolved = [x for x in symbols.values() if x]
    if len(resolved) != len(set(resolved)):
        raise ValueError("行业标的映射须一对一")
    clock = pd.Timedelta(config["signal_time"] + ":00")
    meter.check(plan["estimated_bytes"] + len(raw) * 100)
    snapshots = 0
    counts = Counter()
    result = np.full(len(raw), -1, dtype=np.int32)
    labels = {}
    marked = raw.timestamp.ge(utc(clock_config["coverage_start"])).to_numpy()
    if "_research_eligible" in raw:
        marked &= raw["_research_eligible"].to_numpy()
    mapped = raw.symbol.map(symbols).to_numpy()
    positions = days.groupby(days, sort=False).indices
    before = meter.scanned
    exploration = config["industry_mode"] == "exploration"
    counts["total"] = int(marked.sum())
    counts["unmapped"] = int((pd.isna(mapped) & marked).sum())
    structural = np.zeros(len(raw), dtype=bool)
    for batch in read_batches(store, record, meter, ["timestamp", "symbol", "taxonomy", LABEL],
                              pd.Timestamp(first, tz=zone), pd.Timestamp(last, tz=zone), resolved):
        snapshots += len(batch)
        batch_days = batch.timestamp.dt.tz_convert(zone).dt.normalize()
        for date_key, part in batch.groupby(batch_days, sort=False):
            day = date_key.date().isoformat()
            selection = positions.get(day)
            if selection is None:
                continue
            index = pd.Index(part.symbol)
            if not index.is_unique:
                raise ValueError("行业快照存在重复的证券和交易日")
            offsets = index.get_indexer(mapped[selection])
            found = offsets >= 0
            targets = selection[found]
            if structural[targets].any():
                raise ValueError("行业快照存在重复的证券和交易日")
            structural[targets] = True
            if exploration:
                codes = np.fromiter((labels.setdefault(key, len(labels)) for key in zip(part.taxonomy, part[LABEL])),
                                    dtype=np.int32, count=len(part))
                result[targets] = codes[offsets[found]]
    counts["structural"] = int((structural & marked).sum())
    if available:
        path = store.path(record["path"] + "/" + available["index"])
        meter.scan(path.stat().st_size)
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as known:
            for day, selection in positions.items():
                meter.check(plan["estimated_bytes"] + len(raw) * 100)
                signal = pd.Timestamp(day, tz=zone) + clock
                for pos in selection if materialize and not exploration else selection[marked[selection]]:
                    symbol = mapped[pos]
                    if pd.isna(symbol):
                        continue
                    candidates = known.execute(search, (symbol, day, signal.value)).fetchall()
                    if not candidates:
                        continue
                    winner = candidates[0]
                    if len(candidates) > 1 and candidates[1][:2] == winner[:2]:
                        counts["conflicts"] += int(marked[pos])
                    elif winner[2] >= day:
                        counts["verified"] += int(marked[pos])
                        if not exploration:
                            result[pos] = labels.setdefault(winner[3:], len(labels))
    counts["matched"] = int(((result >= 0) & marked).sum())
    taxonomies, usable = set(), False
    groups = list(labels)
    for selection in positions.values():
        codes = result[selection[marked[selection]]]
        codes = codes[codes >= 0]
        if len(codes):
            unique, frequency = np.unique(codes, return_counts=True)
            taxonomies.update(groups[code][0] for code in unique)
            usable |= bool((frequency >= 2).any())
    if materialize:
        raw[alias] = pd.Categorical.from_codes(result, categories=["/".join(key) for key in labels])
        raw.attrs["classification_fields"] = [*raw.attrs.get("classification_fields", []), alias]
    total = counts["total"]
    return {**config, "name": record.get("display_name", record.get("dataset_slug")), "rows_read": snapshots,
            "scan_bytes": meter.scanned - before, "matched_rows": counts["matched"],
            "unmatched_rows": total - counts["matched"], "coverage": counts["matched"] / total if total else 0,
            "structural_rows": counts["structural"], "verified_rows": counts["verified"], "total_rows": total,
            "conflict_rows": counts["conflicts"], "unmapped_rows": counts["unmapped"],
            "taxonomies": sorted(taxonomies), "blocked": not usable, "evidence_available": bool(available)}
