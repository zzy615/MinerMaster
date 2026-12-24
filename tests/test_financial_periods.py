import ast
from statistics import pstdev

import numpy as np
import pytest

from minermaster.financial_periods import Event, describe, metadata, project, snapshots
from minermaster.formula import Runtime, builtin_catalog


def tree(expression):
    return ast.parse(expression, mode="eval").body


def result(expression, events, kind="flow"):
    return list(snapshots(tree(expression), events, kind))[-1][2]


def test_source_types():
    for name, field, kind in [("01_tushare_income", "revenue", "flow"), ("02_tushare_balancesheet", "total_assets", "stock"),
                              ("03_tushare_cashflow", "n_cashflow_act", "flow"), ("04_tushare_fina_indicator", "roe", "ratio")]:
        record = dict(id="d", version="v", financial_profile=name)
        spec = metadata(record, {"fields": {field: "x"}})["x"]
        assert spec["kind"] == kind and spec["evidence"] == "verified_original"
        assert metadata(record, {"fields": {field: "x"}, "financial_mode": "vendor_disclosure"})["x"]["evidence"] == "vendor_disclosure"


def test_flow_and_lags():
    events = [Event(i, i, "consolidated", v) for i, v in enumerate([10, 30, 60, 100, 15])]
    assert result("fin_single(x)", events[:-1]) == 40
    assert result("fin_ttm(x)", events) == 105
    assert result("fin_qoq(x)", events) == -.625
    assert result("fin_single(x)", events + [Event(6, 4, "single_quarter", 22)]) == 22
    gap = [Event(0, 0, "consolidated", -5), Event(4, 4, "consolidated", 10)]
    assert result("fin_yoy(x)", gap) == 3
    assert result("fin_delta(x,4)", gap) == 15
    assert result("fin_lag(x,4)", gap) == -5
    assert np.isnan(result("fin_lag(x,1)", gap))
    assert np.isnan(result("fin_ttm(x)", gap))
    assert np.isnan(result("fin_yoy(x)", [Event(0, 0, "consolidated", 0), gap[-1]]))
    with pytest.raises(ValueError):
        describe(tree("fin_ttm(x)"), {"x": {"kind": "stock"}})


def test_history_baseline():
    events = [Event(i, i, "consolidated", i*i) for i in range(13)]
    sigma = pstdev([8*i-16 for i in range(4, 12)])
    assert result("fin_surprise(x)", events, "ratio") == pytest.approx(36 / sigma)
    assert result("fin_surprise(x)", events[:-1] + [Event(12, 12, "consolidated", 145)], "ratio") == pytest.approx(37 / sigma)
    assert result("fin_stability(x,2)", events, "ratio") == -11.5
    assert np.isnan(result("fin_surprise(x)", [Event(i, i, "consolidated", i) for i in range(13)], "ratio"))


def test_market_age():
    calendar = np.arange(3, 26)
    events = [Event(1, 4, "consolidated", 12), Event(10, 3, "consolidated", 8), Event(24, 5, "consolidated", 12)]
    stamps = np.array([3, 23, 24])
    np.testing.assert_equal(project(tree("fin_age(x)"), events, "ratio", calendar, stamps)[0], [0, 20, 0])
    np.testing.assert_equal(project(tree("fin_decay(x,20)"), events, "ratio", calendar, stamps)[0], [12, 6, 12])

def test_operator_catalog_and_domains():
    runtime = Runtime()
    catalog = [item for item in builtin_catalog() if item["category"] == "financial"]
    assert len(catalog) == 10
    for entry in catalog:
        assert runtime.parse(entry["example"], ["revenue"]).versions[entry["name"]] == "1"
    assert runtime.history("ts_mean(fin_surprise(x),20)") == 19
    assert describe(tree("fin_surprise(x)"), {"x": {"kind": "flow"}})[2] == 13
    for expr in ("fin_age(x,2)", "fin_lag(x,-1)", "fin_stability(x,1)", "fin_decay(x,0)"):
        with pytest.raises(ValueError):
            runtime.parse(expr, ["x"])
    with pytest.raises(ValueError):
        describe(tree("fin_lag(ts_mean(x,5),4)"), {"x": {"kind": "flow"}})

def test_cross_statement_availability_and_cutoff():
    import pandas as pd
    from minermaster.financial_panel import EventBook
    from minermaster.resources import Meter, Budget
    from minermaster.research_run import compute_signal

    days = pd.date_range("2023-01-01", periods=10, tz="UTC")
    book = EventBook(days.asi8, Meter(Budget(memory_mb=None)))
    book.schema = {"profit": {"kind": "flow"}, "assets": {"kind": "stock"}}
    for field, offset in [("profit", 2), ("assets", 6)]:
        book.events[field]["A"] = [Event(days[0].value, 3, "consolidated", 1),
                                   Event(days[offset].value, 4, "consolidated", 0 if field == "profit" else 2)]
    prices = pd.DataFrame({"A": np.arange(10.) + 1}, index=days)
    prices.attrs["financial_book"] = book
    runtime = Runtime()
    definition = runtime.parse("div(profit,assets)", book.schema)
    signal = compute_signal(runtime, definition, dict.fromkeys(book.schema, prices), prices)
    assert signal.A.iloc[:2].eq(1).all() and signal.A.iloc[2:6].isna().all()
    assert signal.A.iloc[6:].eq(0).all() and signal.attrs["preserve_missing"]
    book.events["assets"]["A"][-1] = Event(days[6].value, 4, "consolidated", 0)
    assert compute_signal(runtime, definition, dict.fromkeys(book.schema, prices), prices).A.iloc[-1:].isna().all()


def test_truncation_all_operators():
    events = [Event(i*3, i, "consolidated", float(i*i+1)) for i in range(16) if i != 13]
    events.extend([Event(49, 13, "consolidated", 170), Event(51, 15, "consolidated", 9999)])
    calendar = np.arange(60)
    for entry in builtin_catalog():
        if entry["category"] != "financial":
            continue
        node = tree(entry["example"])
        full = project(node, events, "flow", calendar, calendar)
        for cut in [1, 19, 45, 49, 50, 52]:
            part = project(node, [e for e in events if e.stamp <= cut], "flow", calendar[:cut+1], calendar[:cut+1])
            for j in (0, 1):
                np.testing.assert_equal(part[j], full[j][:cut+1])
            assert [(row[0], row[1], row[3]) for row in part[2]] == [(r[0], r[1], r[3]) for r in full[2] if r[0] <= cut]

def test_imputation_cutoff(tmp_path, monkeypatch):
    import json
    import pandas as pd
    from minermaster.financial_panel import imputed_events
    from minermaster.resources import Budget, Meter
    from minermaster.store import Workspace
    store = Workspace(tmp_path / "work")
    sources = [dict(id=i, version=i) for i in ("a", "b")]
    for source in sources:
        store.put("dataset", source)
    record = dict(id="derived", financial_imputation=dict(method="m", audit=str(tmp_path)), parent=dict(sources=sources))
    (tmp_path/"summary.json").write_text(json.dumps(dict(method="m", sources=sources, dataset=dict(id="derived"))))
    (tmp_path/"filled_cells.csv").write_text("symbol,available_at,feature,published_fill,model_id,period_end,estimate\n"
                                            "A,2023-04-01T00:00Z,roe,True,test,2023-03-31,4\n")
    stamp = pd.Timestamp("2023-04-01", tz="UTC")
    frame = pd.DataFrame([["A", stamp, "2023-03-31", 4.]])
    monkeypatch.setattr("minermaster.financial_panel.read_batches", lambda *a, **k: [frame])
    for cutoff, valid in [("2023-03-01", True), ("2023-05-01", False), (None, False)]:
        (tmp_path/"models.jsonl").write_text(json.dumps(dict(model_id="test", fit_cutoff=cutoff, train_last="2023-02-01")))
        event, = imputed_events(store, record, ["roe"], ["A"], stamp, Meter(Budget(memory_mb=None)))
        assert ("roe" in event[4]) == valid
