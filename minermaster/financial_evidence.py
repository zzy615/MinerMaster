"""Match Tushare values against local, independently verified first disclosures."""
from collections import Counter
from contextlib import contextmanager
from datetime import date, timedelta
import hashlib
from itertools import groupby
import json
import math
from pathlib import Path
import re
import sqlite3

import pandas as pd


TICKER = re.compile(r"(\d{6})\.(SH|SZ|BJ|XSHG|XSHE|XBSE|XBEI)")
EXCHANGE = {"XSHG": "SH", "XSHE": "SZ", "XBSE": "BJ", "XBEI": "BJ"}
QUARTER_FIELDS = {"revenue", "total_revenue", "n_income_attr_p", "net_profit", "n_cashflow_act"}


def canonical_symbol(symbol):
    match = TICKER.fullmatch(str(symbol).strip().upper())
    return match[1] + "." + EXCHANGE.get(match[2], match[2]) if match else None


def strict_fields(plan):
    return {alias for source in plan.get("auxiliary_sources", []) if source.get("first_disclosure")
            or source.get("financial_mode") == "vendor_disclosure" or source.get("industry_mode")
            or source.get("financial_imputation")
            for alias in source["fields"].values()}


def evidence_source(path, meter):
    path = Path(path).resolve(strict=True)
    if path.suffix.lower() != ".jsonl" or not path.is_file():
        raise ValueError("首发证据须为本机 JSONL 文件")
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(meter.budget.parse_bytes):
            meter.check()
            meter.scan(len(chunk))
            digest.update(chunk)
    return {"path": str(path), "sha256": digest.hexdigest()}


def parse_proof(item):
    if not isinstance(item, dict):
        raise ValueError("每条首发证据须为 JSON 对象")
    symbol = canonical_symbol(item.get("symbol"))
    period = date.fromisoformat(item.get("period_end", ""))
    published = date.fromisoformat(item.get("published_on", ""))
    kind = item.get("kind")
    reference, version, values = (item.get(key) for key in ("reference", "version", "values"))
    if not symbol or published < period or kind not in {"filing", "snapshot"} or not all(
        isinstance(x, str) and x.strip() for x in (reference, version)
    ) or not isinstance(values, dict) or not values or any(
        type(value) not in (float, int) or not math.isfinite(value) for value in values.values()
    ):
        raise ValueError("首发证据缺少有效标的、报告期、原始公告、版本或数值")
    end = item.get("basis", "consolidated")
    if end not in {"consolidated", "single_quarter"}:
        raise ValueError("首发证据须声明合并表或单季合并口径")
    stamp = pd.Timestamp(published + timedelta(days=1), tz="Asia/Shanghai").tz_convert("UTC")
    if kind == "snapshot":
        captured = pd.Timestamp(item.get("captured_at"))
        if captured.tzinfo is None or captured.tz_convert("Asia/Shanghai").date() < published:
            raise ValueError("供应商快照需要不早于公告、含时区的抓取时间")
        stamp = max(stamp, captured)
    return symbol, period.isoformat(), end, stamp.value, json.dumps(values, sort_keys=True), reference, version


@contextmanager
def snapshot_index(path, source, table, meter):
    db = sqlite3.connect(path)
    try:
        db.execute("PRAGMA cache_size=-2048")
        db.execute("CREATE TABLE proof(symbol TEXT, period TEXT, basis TEXT, stamp INTEGER, content TEXT, "
                   "reference TEXT, version TEXT, conflict INTEGER DEFAULT 0, PRIMARY KEY(symbol,period,basis)) WITHOUT ROWID")
        db.execute("CREATE TABLE original(symbol TEXT, period TEXT, basis TEXT, stamp INTEGER, content TEXT, "
                   "reference TEXT, version TEXT, report_type TEXT, priority INTEGER, origins TEXT, "
                   "PRIMARY KEY(symbol,period,basis)) WITHOUT ROWID")
        digest = hashlib.sha256()
        with open(source["path"], "rb") as stream:
            line = 0
            while raw := stream.readline(meter.budget.record_bytes + 1):
                line += 1
                meter.scan(len(raw))
                digest.update(raw)
                meter.check()
                if len(raw) > meter.budget.record_bytes:
                    raise ValueError(f"首发证据第 {line} 行超过记录大小预算")
                if not raw.strip():
                    continue
                try:
                    item = json.loads(raw)
                    if not isinstance(item, dict) or item.get("table") != table:
                        raise ValueError("证据的财务子表与当前导入不一致")
                    record = parse_proof(item)
                except (KeyError, OverflowError, TypeError, ValueError) as exc:
                    raise ValueError(f"首发证据第 {line} 行无效：{exc}") from exc
                db.execute("""INSERT INTO proof(symbol,period,basis,stamp,content,reference,version)
                              VALUES (?,?,?,?,?,?,?) ON CONFLICT(symbol,period,basis) DO UPDATE SET conflict=1
                              WHERE proof.stamp!=excluded.stamp OR proof.content!=excluded.content
                              OR proof.version!=excluded.version OR proof.reference!=excluded.reference""", record)
        if digest.hexdigest() != source["sha256"]:
            raise ValueError("首发证据文件在登记期间已变化")
        yield db
        db.execute("CREATE INDEX original_timeline ON original(symbol,stamp,period)")
        db.execute("DROP TABLE proof")
        db.commit()
        meter.output(path.stat().st_size)
    finally:
        db.close()


def check_originals(db, frame, source):
    counts = Counter()
    has_type = "report_type" in frame
    for values in frame.itertuples(index=False, name=None):
        row = dict(zip(frame.columns, values))
        symbol = canonical_symbol(row.get("symbol"))
        raw_period = str(row.get("period_end"))
        report_type = str(row["report_type"]) if has_type else ""
        if has_type and report_type not in {"1", "2", "5"}:
            counts["excluded_type"] += 1
            continue
        if pd.isna(row["available_at"]) or not symbol or not re.fullmatch(r"\d{8}", raw_period):
            counts["invalid_date_or_symbol"] += 1
            continue
        period = f"{raw_period[:4]}-{raw_period[4:6]}-{raw_period[6:]}"
        basis = "single_quarter" if report_type == "2" else "consolidated"
        proof = db.execute("SELECT stamp,content,reference,version,conflict FROM proof "
                           "WHERE symbol=? AND period=? AND basis=?", (symbol, period, basis)).fetchone()
        if proof is None:
            counts["unverified"] += 1
            continue
        stamp, encoded, reference, version, conflict = proof
        if conflict:
            counts["conflicting_proof"] += 1
            continue
        certified = json.loads(encoded)
        matched = {field: value for field, value in certified.items() if field in row and pd.notna(row[field]) and row[field] == value}
        if not matched:
            counts["value_mismatch"] += 1
            continue
        # Evidence establishes the original version's publication separately from the source's correction date.
        current = db.execute("SELECT content,priority,origins FROM original WHERE symbol=? AND period=? AND basis=?",
                             (symbol, period, basis)).fetchone()
        priority = 0 if report_type == "5" else 1
        origin = {"path": source["path"], "report_type": report_type,
                  "page": str(row.get("_source_page_id", "")), "row": str(row.get("_source_row", ""))}
        origins = {field: origin for field in matched}
        if current:
            current_values, old_priority, old_origins = current
            matched = {**json.loads(current_values), **matched}
            saved_origins = json.loads(old_origins)
            origins = {**origins, **saved_origins} if old_priority <= priority else {**saved_origins, **origins}
            if old_priority < priority:
                report_type, priority = "5", old_priority
            counts["duplicate"] += 1
        else:
            counts["verified"] += 1
        db.execute("INSERT OR REPLACE INTO original VALUES (?,?,?,?,?,?,?,?,?,?)",
                   (symbol, period, basis, stamp, json.dumps(matched), reference, version, report_type, priority,
                    json.dumps(origins, ensure_ascii=False)))
    return counts


def timeline(store, record, fields, symbols, end, meter, *, original_events=False):
    """Yield one known snapshot per symbol and signal timestamp, including late inputs."""
    info = record.get("financial_evidence")
    if not info:
        return
    path = store.path(f"{record['path']}/{info['index']}")
    if not path.is_file():
        raise ValueError("原始披露证据索引缺失，请重新登记财务数据")
    meter.check()
    meter.scan(path.stat().st_size)
    db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
    try:
        db.execute("PRAGMA cache_size=-2048")
        symbols = set(symbols)
        scope = record.get("scope", {})
        from .ingestion import utc
        start = utc(scope["start"]).value if scope.get("start") else pd.Timestamp.min.value
        cutoff = min(end.value, utc(scope["end"]).value) if scope.get("end") else end.value
        cursor = db.execute("SELECT symbol,stamp,period,basis,content FROM original WHERE stamp BETWEEN ? AND ? "
                            "ORDER BY symbol,stamp,period", (start, cutoff))
        rows = ((symbol, stamp, period, basis, json.loads(content))
                for symbol, stamp, period, basis, content in cursor if symbol in symbols)
        if original_events:
            yield from rows
        else:
            yield from disclosure_snapshots(rows, fields, meter)
    finally:
        db.close()


def disclosure_snapshots(rows, fields, meter):
    for symbol, records in groupby(rows, key=lambda row: row[0]):
        meter.check()
        originals = {}
        for stamp, events in groupby(records, key=lambda row: row[1]):
            for _, _, period, basis, values in events:
                originals[(period, basis)] = values
            latest = max(period for period, _ in originals)
            latest_consolidated = max((period for period, basis in originals if basis == "consolidated"), default="")
            year, month, _ = latest.split("-")
            prev = {"06": f"{year}-03-31", "09": f"{year}-06-30", "12": f"{year}-09-30"}.get(month)
            current = originals.get((latest, "consolidated"), {})
            prior = originals.get((prev, "consolidated"), {})
            single = originals.get((latest, "single_quarter"), {})
            consolidated = originals.get((latest_consolidated, "consolidated"), {})
            result = []
            for field in fields:
                base = field.removesuffix("__quarter")
                if base == field:
                    result.append(consolidated.get(field))
                elif base in single:
                    result.append(single[base])
                elif base in current and (month == "03" or base in prior):
                    result.append(current[base] - prior.get(base, 0))
                else:
                    result.append(None)
            yield symbol, stamp, *result
