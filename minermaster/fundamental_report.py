"""Frozen reference portfolios and compact, local event provenance."""
from contextlib import closing
from dataclasses import replace
import json
import math
import os
import sqlite3
import zlib

import numpy as np
import pandas as pd

from .evaluation import evaluate, forward_labels, row_correlations, utc
from .store import uid


def comparison(route, runtime, definition, fields, prices, execution, signal, config, meter, phase):
    from .research_run import formula_values

    components = route["components"]
    if not components:
        return []
    signs = route.setdefault("signs", {})
    matrix = {}
    for key in ("financial", "market"):
        part = runtime.parse(components[key], fields, definition.versions)
        matrix[key] = formula_values(runtime, part, fields, prices, meter)
    matrix["fusion"] = signal
    common = signal.notna() & matrix["market"].notna() & matrix["financial"].notna()
    if components["method"] == "mask":
        matrix["market_full"] = matrix["market"]
    start, end = utc(config.test_start), utc(config.test_end)
    sample = (prices.index >= start) & (prices.index <= end)
    target, _ = forward_labels(prices, config.horizon, delay=config.execution_delay, start=start, end=end)
    output = []
    for name, panel in matrix.items():
        valid = panel if name == "market_full" else panel.where(common)
        valid.attrs = {"preserve_missing": True}
        if phase in {"validation", "training"}:
            ic = row_correlations(valid.loc[sample], target.loc[sample], config.min_samples).mean()
            signs[name] = config.direction if name == "fusion" else (-1 if ic < 0 else 1)
            if name == "market_full":
                signs[name] = signs["market"]
        cfg = replace(config, direction=signs[name], cost_mode="net")
        report = evaluate(valid, prices, cfg, execution, aligned=True, purpose=phase, meter=meter)
        output.append(dict(name=name, direction=signs[name], ic=report["ic"],
                           group_returns=report["group_summary"], net_return=report["strategy"]["returns"],
                           turnover=report["strategy"]["turnover"], samples=int(valid.loc[sample].count().sum()),
                           reason="共同样本或截面变化不足" if report["ic"] is None else None))
    return output


def quarter(q):
    return f"{q // 4}Q{q % 4 + 1}"


def save_trace(store, task_id, factor_id, phase, projection, signal, config, meter):
    index = signal.index
    active = (index >= utc(config.test_start)) & (index <= utc(config.test_end))
    days = index[active].as_unit("ns").asi8
    calendar = projection.book.calendar
    path = store.path(f"artifacts/{task_id}/{factor_id}/financial-{phase}.sqlite")
    temp = path.with_suffix("." + uid() + ".tmp")
    count = 0
    try:
        with closing(sqlite3.connect(temp)) as db:
            db.execute("CREATE TABLE samples(symbol TEXT PRIMARY KEY, content BLOB)")
            db.execute("CREATE TABLE clock(content TEXT)")
            db.execute("INSERT INTO clock VALUES (?)", (json.dumps([days.tolist(), calendar.tolist()]),))
            for i, symbol in enumerate(signal.columns):
                if i % 128 == 0:
                    meter.check()
                events = {}
                independent = set()
                for key, by_symbol in projection.trace.items():
                    items = []
                    for stamp, q, value, deps in by_symbol[symbol]:
                        if stamp > days[-1]:
                            break
                        if items and stamp <= days[0]:
                            items.clear()
                        items.append([stamp, q, math.isfinite(value),
                                      [[quarter(e.quarter), e.stamp, e.basis, e.origin] for e in deps]])
                        if days[0] <= stamp <= days[-1]:
                            independent.add((stamp, q))
                    events[key] = items
                count += len(independent)
                valid = np.packbits(signal.iloc[active, i].notna().to_numpy()).tobytes().hex()
                data = zlib.compress(json.dumps([events, valid]).encode())
                db.execute("INSERT INTO samples VALUES (?,?)", (str(symbol), data))
            db.commit()
        meter.output(temp.stat().st_size)
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)
    return {"events": count, "history": projection.required, "overlapping": config.horizon > 1,
            "phase": phase, "first_symbol": str(signal.columns[0]),
            "first_day": str(index[active][0].tz_convert(config.timezone).date())}


def sample(store, factor, phase, symbol, day):
    if phase not in {"training", "validation", "test", "holdout"}:
        raise ValueError("未知报告阶段")
    path = store.path(f"artifacts/{factor['task_id']}/{factor['id']}/financial-{phase}.sqlite")
    if not path.is_file():
        raise ValueError("该阶段尚无财报明细")
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        row = db.execute("SELECT content FROM samples WHERE symbol=?", (symbol,)).fetchone()
        days, calendar = json.loads(db.execute("SELECT content FROM clock").fetchone()[0])
    zone = factor["report"]["config"]["timezone"]
    dates = pd.to_datetime(days, utc=True).tz_convert(zone).strftime("%Y-%m-%d").tolist()
    if not row or day not in dates:
        raise ValueError("请选择该阶段内的交易日和股票")
    i = dates.index(day)
    events, mask = json.loads(zlib.decompress(row[0]))
    valid = bool(np.unpackbits(np.frombuffer(bytes.fromhex(mask), dtype=np.uint8))[i])
    details = []
    for key, items in events.items():
        selected = next((item for item in reversed(items) if item[0] <= days[i]), None)
        if not selected:
            details.append({"field": key, "reason": "尚未披露"})
            continue
        stamp, q, known, deps = selected
        age = int(np.searchsorted(calendar, days[i]) - np.searchsorted(calendar, stamp))
        details.append(dict(field=key, period=quarter(q), age=age,
                            available=pd.Timestamp(stamp, tz="UTC").tz_convert(zone).isoformat(),
                            reason=None if known else "缺季、冲突或无效计算",
                            inputs=[dict(period=p, available=pd.Timestamp(t, tz="UTC").tz_convert(zone).isoformat(),
                                         basis=basis, origin=origin) for p, t, basis, origin in deps]))
    reason = None
    if not valid:
        reason = next((r["reason"] for r in details if r.get("reason")), None)
        if not reason:
            reason = "跨表报告期未齐" if len({r.get("period") for r in details}) > 1 else "筛选、行情资格或公式结果无效"
    return dict(day=day, symbol=symbol, valid=valid, reason=reason, details=details)
