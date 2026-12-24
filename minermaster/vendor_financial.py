"""Build PIT snapshots from supplier-declared disclosure vintages."""
from collections import Counter
from itertools import groupby
import math

import pandas as pd

from .financial_evidence import disclosure_snapshots
from .ingestion import read_batches


def vendor_snapshots(store, record, fields, symbols, end, meter, estimated_bytes, diagnostics):
    base = list(dict.fromkeys(field.removesuffix("__quarter") for field in fields))
    originals = vendor_original_events(store, record, base, symbols, end, meter, estimated_bytes, diagnostics)
    yield from disclosure_snapshots((row[:5] for row in originals), fields, meter)


def vendor_original_events(store, record, base, symbols, end, meter, estimated_bytes, diagnostics):
    columns = ["symbol", "period_end", "available_at"]
    has_type = any(field["mapped_to"] == "report_type" for field in record["fields"])
    if has_type:
        columns.append("report_type")
    rows = []
    size = 0
    for batch in read_batches(store, record, meter, [*columns, *base], end=end, symbols=symbols):
        diagnostics["read"] += len(batch)
        period = pd.to_datetime(batch.period_end, format="%Y%m%d", errors="coerce")
        stamp = pd.to_datetime(batch.available_at, utc=True, errors="coerce")
        valid = stamp.notna() & period.notna() & (stamp.dt.tz_convert("Asia/Shanghai").dt.tz_localize(None) > period)
        diagnostics["invalid_date"] += int((~valid).sum())
        types = batch.report_type.astype("string") if has_type else pd.Series("1", index=batch.index)
        original = types.isin(("1", "2", "5"))
        diagnostics["excluded_type"] += int((valid & ~original).sum())
        keep = valid & original
        part = batch.loc[keep, ["symbol", *base]].copy()
        for name in base:
            part[name] = pd.to_numeric(part[name], errors="coerce")
        part["period"] = period.loc[keep].dt.strftime("%Y-%m-%d")
        part["stamp"] = stamp.loc[keep].map(lambda value: value.value)
        part["basis"] = types.loc[keep].eq("2").map({True: "single_quarter", False: "consolidated"})
        part["priority"] = types.loc[keep].ne("5").astype("uint8")
        if not part.empty:
            size += int(part.memory_usage(deep=True).sum())
            meter.check(estimated_bytes + size * 5)
            rows.append(part)
    if not rows:
        return
    events = pd.concat(rows, ignore_index=True)
    rows.clear()
    identity = ["symbol", "period", "basis"]
    events.sort_values([*identity, "stamp", "priority"], inplace=True)

    def originals():
        ordered = events[[*identity, "stamp", "priority", *base]].itertuples(index=False, name=None)
        for (symbol, period, basis), observations in groupby(ordered, key=lambda row: row[:3]):
            _, _, _, stamp, priority, *first = next(observations)
            candidates = [set() for _ in base]
            for bucket, value in zip(candidates, first):
                if not pd.isna(value) and math.isfinite(float(value)):
                    bucket.add(float(value))
            for row in observations:
                if row[3:5] != (stamp, priority):
                    diagnostics["later_or_lower_priority"] += 1
                    continue
                diagnostics["same_vintage"] += 1
                for bucket, value in zip(candidates, row[5:]):
                    if not pd.isna(value) and math.isfinite(float(value)):
                        bucket.add(float(value))
            conflicts = tuple(name for name, bucket in zip(base, candidates) if len(bucket) > 1)
            diagnostics["conflicting_fields"] += len(conflicts)
            yield (symbol, int(stamp), period, basis,
                   {name: next(iter(bucket)) for name, bucket in zip(base, candidates) if len(bucket) == 1}, conflicts)

    selected = sorted(originals(), key=lambda row: row[:4])
    diagnostics["supplier_vintages"] = len(selected)
    yield from selected
