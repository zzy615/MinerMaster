"""Point-in-time event inputs shared by preflight, training and frozen replay."""
import ast
from collections import Counter, defaultdict
import csv
import json
from math import nan

import numpy as np
import pandas as pd

from .financial_evidence import canonical_symbol, timeline
from .financial_periods import Event, OPERATORS, describe, metadata, project, quarter_number
from .ingestion import read_batches
from .vendor_financial import vendor_original_events


def imputed_events(store, record, fields, symbols, end, meter):
    info = record["financial_imputation"]
    audit = (store.root.parent / info["audit"]).resolve()
    sources = record["parent"]["sources"]
    for source in sources:
        if store.get("dataset", source["id"])["version"] != source["version"]:
            raise ValueError("填补面板依赖版本已改变")
    summary, models, fills = (audit / name for name in ("summary.json", "models.jsonl", "filled_cells.csv"))
    if not all(p.is_file() for p in (summary, models, fills)):
        raise ValueError("填补面板缺少拟合截止或预测明细")
    meter.scan(sum(p.stat().st_size for p in (summary, models, fills)))
    report = json.loads(summary.read_text(encoding="utf-8"))
    if report["sources"] != sources or report["method"] != info["method"] or report["dataset"]["id"] != record["id"]:
        raise ValueError("填补审计与输入版本不符")
    verified = {}
    with models.open(encoding="utf-8") as stream:
        for line in stream:
            model = json.loads(line)
            cutoff = model.get("fit_cutoff")
            if cutoff and model.get("train_last") and model["train_last"] < cutoff:
                verified[model["model_id"]] = pd.Timestamp(cutoff, tz="Asia/Shanghai")
    estimates = {}
    published = 0
    with fills.open(encoding="utf-8-sig", newline="") as stream:
        for row in csv.DictReader(stream):
            if row["published_fill"] != "True":
                continue
            published += 1
            if row["feature"] in fields and row["symbol"] in symbols:
                stamp = pd.Timestamp(row["available_at"])
                if stamp <= end:
                    estimates[row["symbol"], stamp.value, row["feature"]] = row
    if published != report.get("published_fills", published):
        raise ValueError("填补审计行数与已发布估计值不符")
    if len(sources) != 2:
        raise ValueError("填补面板缺少原始输入")
    columns = ["symbol", "available_at", "period_end", *fields]
    for batch in read_batches(store, record, meter, columns, end=end, symbols=symbols):
        for symbol, stamp, period, *values in batch.itertuples(index=False, name=None):
            stamp = pd.Timestamp(stamp)
            origins, result = {}, {}
            for field, value in zip(fields, values):
                row = estimates.get((symbol, stamp.value, field))
                if row:
                    cutoff = verified.get(row["model_id"])
                    if (cutoff is None or cutoff > stamp or str(period)[:10] != row["period_end"]
                            or not np.isclose(value, float(row["estimate"]))):
                        origins[field] = "invalid_fit"
                        continue
                    origins[field] = row["model_id"] + "@" + str(cutoff.date())
                result[field] = value
            yield symbol, stamp.value, period, "consolidated", result, origins


def load_source(store, record, source, plan, raw, meter, book, materialize):
    schema = metadata(record, source)
    book.schema.update(schema)
    fields = sorted({spec["field"] for spec in schema.values()})
    mapping = source.get("symbol_map")
    symbols = {}
    for ticker in plan["symbols"]:
        symbol = canonical_symbol(mapping.get(ticker) if mapping else ticker)
        if symbol:
            if symbol in symbols:
                raise ValueError("同一财务证券不能映射到多个主标的")
            symbols[symbol] = ticker
    end = raw.timestamp.max()
    diagnostics = Counter()
    start = meter.scanned
    if record.get("financial_imputation"):
        rows = imputed_events(store, record, fields, symbols, end, meter)
    elif source.get("financial_mode") == "vendor_disclosure":
        rows = vendor_original_events(store, record, fields, list(symbols), end, meter,
                                      plan["estimated_bytes"], diagnostics)
    else:
        rows = timeline(store, record, fields, symbols, end, meter, original_events=True)
    count = 0
    for symbol, stamp, period, basis, data, *extra in rows:
        q = quarter_number(period)
        if q is None or stamp > end.value:
            diagnostics["invalid_period"] += 1
            continue
        count += 1
        origins = extra[0] if extra else {}
        for alias, spec in schema.items():
            field = spec["field"]
            origin = origins.get(field, "original") if isinstance(origins, dict) else (
                "conflict" if field in origins else "original")
            if basis == "single_quarter" and spec["kind"] not in {"single", "flow"}:
                continue
            book.events[alias][symbols[symbol]].append(Event(stamp, q, basis, data.get(field, nan), origin))
        if count % 4096 == 0:
            meter.check(plan["estimated_bytes"])
    stamps = raw.timestamp.dt.as_unit("ns").array.asi8
    visible = raw.timestamp.ge(pd.Timestamp(plan["effective_range"]["first"])).to_numpy()
    if "_research_eligible" in raw:
        visible &= raw["_research_eligible"].to_numpy(dtype=bool)
    matched = np.zeros(len(raw), dtype=bool)
    coverage = {}
    gaps = {}
    positions = raw.groupby("symbol", sort=False).indices
    for alias, spec in schema.items():
        values = np.full(len(raw), nan)
        missing = 0
        for ticker, events in book.events[alias].items():
            events.sort(key=lambda e: e.stamp)
            quarters = {event.quarter for event in events}
            missing += max(quarters) - min(quarters) + 1 - len(quarters)
            idx = positions.get(ticker)
            if idx is None:
                continue
            series, _, rows = project(ast.Name(id=alias), events, spec["kind"], book.calendar, stamps[idx])
            expire(series, stamps[idx], rows, spec)
            values[idx] = series
        coverage[alias] = int((np.isfinite(values) & visible).sum())
        matched |= np.isfinite(values)
        gaps[alias] = missing
        if materialize:
            raw[alias] = values
    total = int(visible.sum())
    n = int((matched & visible).sum())
    return {**source, "name": record.get("display_name") or record["id"], "mapped_symbols": len(symbols),
            "first_disclosure": not record.get("financial_imputation") and source.get("financial_mode") != "vendor_disclosure",
            "financial_imputation": record.get("financial_imputation"), "rows_read": count,
            "scan_bytes": meter.scanned - start, "field_matches": coverage, "quarter_gaps": gaps,
            "matched_rows": n, "unmatched_rows": total - n, "coverage": n / total if total else 0,
            "blocked": not n, "diagnostics": dict(diagnostics), "financial_schema": schema}


def expire(series, stamps, rows, spec):
    if rows and spec.get("max_age_seconds"):
        times = np.asarray([r[0] for r in rows])
        pos = np.searchsorted(times, stamps, side="right") - 1
        series[stamps - times[pos] > spec["max_age_seconds"] * 10**9] = nan


class EventBook:
    def __init__(self, calendar, meter):
        self.calendar = calendar
        self.meter = meter
        self.schema = {}
        self.caps = {}
        self.events = defaultdict(lambda: defaultdict(list))

    def __deepcopy__(self, memo):
        # Pandas copies attrs on every slice. The immutable event rows belong to the stage.
        return self

    def bind(self, prices):
        self.last = None
        return Projection(self, prices)


def financial_nodes(node, schema):
    if isinstance(node, ast.Name) and node.id in schema or isinstance(node, ast.Call) and node.func.id in OPERATORS:
        yield node
    else:
        for child in node.args if isinstance(node, ast.Call) else ast.iter_child_nodes(node):
            yield from financial_nodes(child, schema)


class Projection:
    def __init__(self, book, prices):
        self.book = book
        self.prices = prices
        self.blocks = {}
        self.trace = {}
        self.required = {}

    def prepare(self, root, fields):
        nodes = {ast.unparse(node): node for node in financial_nodes(root, self.book.schema)}
        index, columns = self.prices.index, self.prices.columns
        stamps = index.as_unit("ns").asi8
        valid = self.prices.notna().to_numpy()
        anchor = None
        self.book.meter.check(self.prices.size * (16 * len(nodes) + 12))
        for key, node in nodes.items():
            alias, _, history = describe(node, self.book.schema)
            self.required[key] = history
            spec = self.book.schema[alias]
            values = np.full(self.prices.shape, nan)
            periods = np.full(self.prices.shape, -1, dtype=np.int32)
            self.trace[key] = {}
            for i, symbol in enumerate(columns):
                if i % 128 == 0:
                    self.book.meter.check()
                events = self.book.events[alias].get(symbol, ())
                series, quarters, rows = project(node, events, spec["kind"], self.book.calendar, stamps)
                expire(series, stamps, rows, spec)
                values[:, i], periods[:, i] = series, quarters
                self.trace[key][symbol] = rows
            valid &= np.isfinite(values)
            if anchor is not None:
                valid &= periods == anchor
            else:
                anchor = periods
            self.blocks[key] = pd.DataFrame(values, index=index, columns=columns)
        self.valid = pd.DataFrame(valid, index=index, columns=columns)
        for key, value in self.blocks.items():
            self.blocks[key] = value.where(self.valid)
        prepared = {}
        for name, panel in fields.items():
            if name in self.blocks:
                prepared[name] = self.blocks[name]
            elif panel.attrs.get("classification"):
                prepared[name] = panel
            elif name in self.book.caps:
                prepared[name] = panel.where(self.valid & panel.gt(0)) * self.book.caps[name]
            else:
                prepared[name] = panel.where(self.valid)
        return prepared

    def resolve(self, node):
        return self.blocks[ast.unparse(node)]
