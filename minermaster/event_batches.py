"""Disk-bounded aggregation for unordered trade and full-snapshot batches."""
from contextlib import closing
import json
import sqlite3
from tempfile import TemporaryDirectory

import pandas as pd

from .ingestion import read_batches
from .resources import BudgetExceeded


TRADE_UPSERT = """
INSERT INTO bars VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)
ON CONFLICT(symbol, window) DO UPDATE SET
    open = CASE WHEN excluded.first_ts < bars.first_ts THEN excluded.open ELSE bars.open END,
    close = CASE WHEN excluded.last_ts >= bars.last_ts THEN excluded.close ELSE bars.close END,
    high = MAX(bars.high, excluded.high),
    low = MIN(bars.low, excluded.low),
    volume = bars.volume + excluded.volume,
    first_ts = MIN(bars.first_ts, excluded.first_ts),
    last_ts = MAX(bars.last_ts, excluded.last_ts)
"""

SNAPSHOT_UPSERT = """
INSERT INTO bars VALUES(?, ?, ?, ?, ?, ?)
ON CONFLICT(symbol, window) DO UPDATE SET
    close = excluded.close, spread = excluded.spread, imbalance = excluded.imbalance,
    timestamp = excluded.timestamp
WHERE excluded.timestamp >= bars.timestamp
"""


def event_bars(store, source, meter, frequency, scope, snapshot=False):
    step = pd.Timedelta(frequency)
    if step <= pd.Timedelta(0):
        raise ValueError("派生频率必须为正")
    zone = source["timezone"]
    incremental = snapshot == "incremental"
    if snapshot:
        if incremental:
            fields = {field["mapped_to"] for field in source["fields"]}
            values = ["kind", "sequence", "bids", "asks"]
            if "first_sequence" in fields:
                values.append("first_sequence")
        elif source["adapter"] == "l1":
            values = ["bid_px_1", "ask_px_1", "bid_sz_1", "ask_sz_1"]
        else:
            values = ["bids[0].price", "asks[0].price", "bids[0].amount", "asks[0].amount"]
        columns = ["close", "spread", "imbalance"]
        layout = "close REAL, spread REAL, imbalance REAL, timestamp INTEGER"
        insert = SNAPSHOT_UPSERT
    else:
        values = ["price", "quantity"]
        columns = ["open", "high", "low", "close", "volume"]
        layout = "open REAL, high REAL, low REAL, close REAL, volume REAL, first_ts INTEGER, last_ts INTEGER"
        insert = TRADE_UPSERT
    if meter.budget.output_bytes < 8192:
        raise BudgetExceeded("磁盘预算不足以创建派生索引")
    with TemporaryDirectory(dir=store.path("staging"), prefix="events-") as temp:
        with closing(sqlite3.connect(f"{temp}/bars.sqlite")) as db:
            db.execute("PRAGMA journal_mode=OFF")
            db.execute("PRAGMA cache_size=-2048")
            page_size = db.execute("PRAGMA page_size").fetchone()[0]
            maximum = meter.budget.output_bytes // page_size
            db.execute(f"PRAGMA max_page_count={maximum}")
            db.execute(f"CREATE TABLE bars(symbol TEXT, window INTEGER, {layout}, PRIMARY KEY(symbol, window)) WITHOUT ROWID")
            if incremental:
                collect_book_changes(store, source, meter, db, scope, values, zone, step)
            else:
                for frame in read_batches(store, source, meter, ["timestamp", "symbol", *values], **scope):
                    meter.check(int(frame.memory_usage(deep=True).sum()) * 2)
                    try:
                        db.executemany(insert, observations(frame, zone, step, snapshot))
                    except sqlite3.OperationalError as exc:
                        if getattr(exc, "sqlite_errorname", "") == "SQLITE_FULL":
                            raise BudgetExceeded("事件派生暂存磁盘预算耗尽") from exc
                        raise
            disk_bytes = db.execute("PRAGMA page_count").fetchone()[0] * page_size
            meter.output(disk_bytes)
            count = db.execute("SELECT count(*) FROM bars").fetchone()[0]
            meter.check(count * (280 + 24 * len(columns)))
            cursor = db.execute(f"SELECT symbol, window, {', '.join(columns)} FROM bars")
            parts = []
            result_columns = ["symbol", "timestamp", *columns]
            while rows := cursor.fetchmany(meter.budget.batch_rows):
                meter.check(len(rows) * (280 + 24 * len(columns)))
                parts.append(pd.DataFrame.from_records(rows, columns=result_columns))
            if not parts:
                raise ValueError("选定范围没有可用事件")
            frame = pd.concat(parts, ignore_index=True)
    frame["timestamp"] = pd.to_datetime(frame.timestamp, unit="ns", utc=True)
    return frame


def window_end(timestamp, zone, step):
    local = timestamp.tz_convert(zone)
    left = local.floor(step, ambiguous=bool(local.dst()), nonexistent="shift_forward")
    if step >= pd.Timedelta(days=1):
        wall_end = left.tz_localize(None) + step
        return wall_end.tz_localize(zone, ambiguous=False, nonexistent="shift_forward").value
    return (left + step).value


def observations(frame, zone, step, snapshot):
    for timestamp, symbol, *values in frame.itertuples(index=False, name=None):
        window = window_end(timestamp, zone, step)
        stamp = timestamp.value
        if snapshot:
            bid, ask, bid_size, ask_size = values
            if pd.isna(bid) or pd.isna(ask) or bid <= 0 or ask < bid:
                continue
            bid_size = 0 if pd.isna(bid_size) else bid_size
            ask_size = 0 if pd.isna(ask_size) else ask_size
            if min(bid_size, ask_size) < 0:
                raise ValueError("盘口挂单量不得为负")
            total = bid_size + ask_size
            yield symbol, window, (bid + ask) / 2, ask - bid, (bid_size - ask_size) / total if total else 0, stamp
        else:
            price, quantity = values
            if pd.isna(price) or pd.isna(quantity) or price <= 0 or quantity < 0:
                raise ValueError("非法逐笔价格或数量")
            yield symbol, window, price, price, price, price, quantity, stamp, stamp


def collect_book_changes(store, source, meter, db, scope, fields, zone, step):
    from .events import OrderBook
    from .ingestion import utc

    db.execute("CREATE TABLE updates(symbol TEXT, stamp INTEGER, ordinal INTEGER, data TEXT, PRIMARY KEY(symbol, stamp, ordinal)) WITHOUT ROWID")
    ordinal = 0
    for frame in read_batches(store, source, meter, ["timestamp", "symbol", *fields],
                              end=scope.get("end"), symbols=scope.get("symbols")):
        meter.check(int(frame.memory_usage(deep=True).sum()) * 3)

        def entries():
            for index, (timestamp, symbol, kind, sequence, bids, asks, *first) in enumerate(frame.itertuples(index=False, name=None)):
                parse = lambda levels: json.loads(levels) if isinstance(levels, str) else levels
                first_sequence = int(first[0]) if first and not pd.isna(first[0]) else None
                payload = json.dumps([kind, int(sequence), parse(bids), parse(asks), first_sequence],
                                     default=lambda value: value.tolist())
                if len(payload.encode("utf-8")) > meter.budget.record_bytes:
                    raise BudgetExceeded("订单簿单条更新超出记录预算")
                yield symbol, timestamp.value, ordinal + index, payload

        try:
            db.executemany("INSERT INTO updates VALUES(?, ?, ?, ?)", entries())
        except sqlite3.OperationalError as exc:
            if getattr(exc, "sqlite_errorname", "") == "SQLITE_FULL":
                raise BudgetExceeded("订单簿重建暂存磁盘预算耗尽") from exc
            raise
        ordinal += len(frame)
    earliest = utc(scope["start"]).value if scope.get("start") else None
    last_symbol = None
    book = None
    for index, (symbol, stamp, payload) in enumerate(
        db.execute("SELECT symbol, stamp, data FROM updates ORDER BY symbol, stamp, ordinal")
    ):
        if symbol != last_symbol:
            book, last_symbol = OrderBook(), symbol
        if index % 128 == 0:
            meter.check()
            if (len(book.bids) + len(book.asks)) * 120 > meter.budget.batch_bytes:
                raise BudgetExceeded("订单簿状态超过内存预算")
        book.update(*json.loads(payload))
        if (earliest is not None and stamp < earliest) or not book.bids or not book.asks:
            continue
        bid, ask = max(book.bids), min(book.asks)
        bid_qty, ask_qty = sum(book.bids.values()), sum(book.asks.values())
        total = bid_qty + ask_qty
        end = window_end(pd.Timestamp(stamp, unit="ns", tz="UTC"), zone, step)
        try:
            db.execute(SNAPSHOT_UPSERT, (symbol, end, (bid + ask) / 2, ask - bid,
                                        (bid_qty - ask_qty) / total if total else 0, stamp))
        except sqlite3.OperationalError as exc:
            if getattr(exc, "sqlite_errorname", "") == "SQLITE_FULL":
                raise BudgetExceeded("订单簿派生暂存磁盘预算耗尽") from exc
            raise


def financial_asof(store, financial, prices, meter, start, end, symbols):
    """Keep the announcement index on disk and join only the selected price rows."""
    price_delay = pd.Timedelta(prices["frequency"]) if prices.get("timestamp_semantics") == "bar_open" else pd.Timedelta(0)
    price_start = pd.Timestamp(start) - price_delay if start else None
    price_end = pd.Timestamp(end) - price_delay if end else None
    right_fields = [field["mapped_to"] for field in financial["fields"]
                    if field["mapped_to"] not in {"timestamp", "symbol", "available_at", "period_end"}]
    if meter.budget.output_bytes < 8192:
        raise BudgetExceeded("磁盘预算不足以创建财务关联索引")
    with TemporaryDirectory(dir=store.path("staging"), prefix="financial-") as folder:
        with closing(sqlite3.connect(f"{folder}/asof.sqlite")) as db:
            db.execute("PRAGMA journal_mode=OFF")
            db.execute("PRAGMA cache_size=-2048")
            page_size = db.execute("PRAGMA page_size").fetchone()[0]
            db.execute(f"PRAGMA max_page_count={meter.budget.output_bytes // page_size}")
            db.execute("CREATE TABLE reports(symbol TEXT, stamp INTEGER, ordinal INTEGER, data TEXT, PRIMARY KEY(symbol, stamp, ordinal)) WITHOUT ROWID")
            ordinal = 0
            for batch in read_batches(store, financial, meter, ["symbol", "timestamp", *right_fields], end=end, symbols=symbols):
                meter.check(int(batch.memory_usage(deep=True).sum()) * 6)
                stamps = [value.value for value in batch.timestamp]
                payloads = [
                    json.dumps({name: None if pd.isna(value) else value for name, value in zip(right_fields, row)}, default=str)
                    for row in batch[right_fields].itertuples(index=False, name=None)
                ]
                try:
                    db.executemany("INSERT INTO reports VALUES(?, ?, ?, ?)",
                                   ((symbol, stamp, ordinal + offset, payload)
                                    for offset, (symbol, stamp, payload) in enumerate(zip(batch.symbol, stamps, payloads))))
                except sqlite3.OperationalError as exc:
                    if getattr(exc, "sqlite_errorname", "") == "SQLITE_FULL":
                        raise BudgetExceeded("财务关联暂存磁盘预算耗尽") from exc
                    raise
                ordinal += len(stamps)
            used = db.execute("PRAGMA page_count").fetchone()[0] * page_size
            meter.output(used)
            batches, size = [], 0
            for left in read_batches(store, prices, meter, start=price_start, end=price_end, symbols=symbols):
                left = left.reset_index(drop=True)
                left["timestamp"] += price_delay
                names = {name: f"{name}_financial" if name in left else name for name in right_fields}
                if len(set(names.values()) | set(left.columns)) != len(names) + len(left.columns):
                    raise ValueError("财务列后缀与行情字段重名")
                joined = []
                observed = 0
                for symbol, timestamp in zip(left.symbol, left.timestamp):
                    result = db.execute("SELECT data FROM reports WHERE symbol=? AND stamp<=? ORDER BY stamp DESC, ordinal DESC LIMIT 1",
                                        (symbol, timestamp.value)).fetchone()
                    payload = result[0] if result else "{}"
                    observed += len(payload) * 8 + len(right_fields) * 80
                    if observed > meter.budget.batch_bytes:
                        raise BudgetExceeded("财务关联批次超出内存预算，请减少批次行数")
                    joined.append(json.loads(payload))
                right = pd.DataFrame.from_records(joined, columns=right_fields).rename(columns=names)
                combined = pd.concat([left, right], axis=1)
                size += int(combined.memory_usage(deep=True).sum())
                meter.check(size * 3)
                batches.append(combined)
            if not batches:
                raise ValueError("范围内没有可用行情")
            return pd.concat(batches, ignore_index=True)
