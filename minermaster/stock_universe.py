"""Daily eligibility for the local mainland vendor's equity bars."""
from collections import Counter
from functools import lru_cache
import os
from pathlib import Path

import pandas as pd

from .batch_io import batches
from .financial_evidence import canonical_symbol


def universe_version(store, record):
    fields = {field["mapped_to"]: field["name"] for field in record["fields"]}
    l1 = record.get("adapter") == "l1" and record["data_type"] == "orderbook"
    if not l1 and not (record["data_type"] == "bars" and record["asset_class"] == "equity"
            and record["market"] == "cn" and record["frequency"] == "1d"
            and fields.get("symbol") == "secID" and "isOpen" in fields):
        return None
    root = Path(os.getenv("MINERMASTER_STOCK_STATUS_ROOT", "F:/daily_data/08_stock_status")).resolve()
    files = sorted([*(root / "08_vendor_daily_trading_status").glob("*/*.csv"),
                    *(root / "10_vendor_st_daily_by_year").glob("*.csv")])
    if not any(path.parent.name == "10_vendor_st_daily_by_year" for path in files):
        raise ValueError("缺少 A 股每日 ST 状态目录，请检查 MINERMASTER_STOCK_STATUS_ROOT")
    signature = [(str(path.relative_to(root)), stat.st_size, stat.st_mtime_ns)
                 for path in files if (stat := path.stat())]
    if l1:
        return {"root": str(root), "l1": True, "version": store.cache_key(["cn-l1-v1", signature])}
    return {"root": str(root), "version": store.cache_key(["cn-a-daily-v1", signature])}


@lru_cache(maxsize=32768)
def _symbol(value):
    return canonical_symbol(value)


def _status_rows(path, meter):
    size = path.stat().st_size
    if size > meter.budget.batch_bytes or size > meter.budget.record_bytes:
        columns = ["secID", "isOpen"]
        if "ticker" in pd.read_csv(path, nrows=0).columns:
            columns.append("ticker")
        yield from batches(path, meter, columns, tuple(c for c in columns if c != "isOpen"))
        return
    meter.check(size * 8)
    meter.scan(size)
    meter.source_bytes += size
    yield pd.read_csv(path, usecols=lambda col: col in {"secID","ticker","isOpen"},
                      dtype={"secID": str, "ticker": str}, keep_default_na=False)


def _year_st(root, year, meter):
    path = root / "10_vendor_st_daily_by_year" / f"{year}.csv"
    if not path.is_file():
        raise ValueError(f"缺少 {year} 年每日 ST 状态")
    marked = {}
    for data in batches(path, meter, ["tradeDate", "secID", "STflg"], ("secID", "STflg", "tradeDate")):
        flagged = data[data.STflg.str.upper().str.contains("ST", regex=False, na=False)]
        for date, group in flagged.groupby("tradeDate"):
            marked.setdefault(date, set()).update(group.secID.map(canonical_symbol).dropna())
    return marked


def _day_status(root, year, day, l1, meter):
    path = root / "08_vendor_daily_trading_status" / year / f"{day}.csv"
    aliases, open_status = {}, {}
    if l1 and not path.is_file():
        raise ValueError(f"{day} 缺少每日交易状态文件")
    if path.is_file():
        for rows in _status_rows(path, meter):
            if l1 and "ticker" in rows:
                for sec, ticker in zip(rows.secID.map(_symbol), rows.ticker):
                    if not sec or not str(ticker).isdigit():
                        continue
                    alias = str(ticker).zfill(6) + sec[6:]
                    if aliases.setdefault(alias, sec) != sec:
                        raise ValueError(f"{day} {alias} 有冲突的证券标识")
            for symbol, is_open in zip(rows.secID.map(_symbol), pd.to_numeric(rows.isOpen, errors="coerce")):
                if symbol and is_open in (0, 1):
                    if symbol in open_status and open_status[symbol] != is_open:
                        raise ValueError(f"{day} {symbol} 有冲突的停牌状态")
                    open_status[symbol] = is_open
    result = aliases, open_status
    return result


class StockUniverse:
    def __init__(self, version, meter):
        self.l1 = version.get("l1", False)
        self.root = Path(version["root"])
        self.meter = meter
        self.counts = Counter()
        self.year = self.day = None
        self.st = self.open = None

    def status(self, day):
        year = day[:4]
        if self.year != year:
            self.st = _year_st(self.root, year, self.meter)
            self.year = year
        if self.day != day:
            self.aliases, self.open = _day_status(self.root, year, day, self.l1, self.meter)
            self.day = day
        return self.st.get(day, set()), self.open

    def apply(self, frame, visible):
        symbols = frame.symbol.map(_symbol).astype("string")
        beijing = symbols.str.endswith(".BJ", na=False)
        b_shares = symbols.str.fullmatch(r"(900\d{3}\.SH|200\d{3}\.SZ)", na=False)
        mainland = symbols.str.endswith((".SH", ".SZ"), na=False) & ~b_shares
        self.counts.update(beijing=int((visible & beijing).sum()), b_shares=int((visible & b_shares).sum()),
                           unknown_market=int((visible & ~mainland & ~beijing & ~b_shares).sum()))
        frame = frame.loc[mainland].copy()
        symbols = symbols.loc[frame.index]
        unique_days = frame.timestamp.drop_duplicates()
        dates = frame.timestamp.map(dict(zip(unique_days, unique_days.dt.tz_convert("Asia/Shanghai").dt.strftime("%Y-%m-%d"))))
        active = (pd.Series(False, index=frame.index) if self.l1 else
                  pd.to_numeric(frame.isOpen, errors="coerce").eq(1))
        st = pd.Series(False, index=frame.index)
        unknown = pd.Series(False, index=frame.index)
        used_inline = pd.Series(False, index=frame.index)
        for day, group in dates.groupby(dates, sort=False):
            flagged, status = self.status(day)
            keys = symbols.loc[group.index]
            if self.l1:
                mapped = keys.map(self.aliases).fillna(keys)
                self.counts.update(mapped_alias=int((visible.loc[group.index] & mapped.ne(keys)).sum()))
                keys = mapped
                flagged = {self.aliases.get(x,x) for x in flagged}
            st.loc[group.index] = keys.isin(flagged)
            external = keys.map(status)
            if self.l1:
                missing = external.isna()
                unknown.loc[group.index] = missing
                self.counts.update(missing_status=int((visible.loc[group.index] & missing).sum()))
            else:
                used_inline.loc[group.index] = external.isna()
            known = external.dropna()
            active.loc[known.index] = known.eq(1)
        frame["_research_eligible"] = active & ~st
        frame["_research_open"] = active
        visible = visible.loc[frame.index]
        self.counts.update(st=int((visible & st & active).sum()), suspended=int((visible & ~active & ~unknown).sum()),
                           eligible=int((visible & active & ~st).sum()), inline_status=int((visible & used_inline).sum()))
        return frame


class EntryEligibility:
    def __init__(self, panel):
        self.panel = panel

    def __deepcopy__(self, memo):
        # The shared mask is read-only. pandas copies attrs during slices.
        return self
