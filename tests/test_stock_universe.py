from collections import Counter

import pandas as pd

from minermaster.evaluation import EvaluationConfig, backtest, forward_labels
from minermaster.industry import symbol_index
from minermaster.research_input import research_panels
from minermaster.resources import Budget, Meter
from minermaster.stock_universe import StockUniverse
from minermaster.vendor_financial import vendor_snapshots


def test_primary_only_universe_plan_can_be_archived(tmp_path, monkeypatch):
    from minermaster.store import Workspace
    from minermaster.research_input import prepare
    from dataclasses import asdict
    from minermaster.formula import Runtime
    from minermaster.library import FactorLibrary

    store = Workspace(tmp_path / "workspace")
    monkeypatch.setenv("MINERMASTER_STOCK_STATUS_ROOT", str(tmp_path))
    folder = tmp_path / "10_vendor_st_daily_by_year"
    folder.mkdir()
    (folder / "2024.csv").write_text("tradeDate,secID,STflg\n2024-01-05,000002.XSHE,ST\n")
    bars = pd.DataFrame(dict(timestamp=pd.date_range("2024-01-01", periods=20, tz="UTC"),
                             secID="000001.XSHE", isOpen=1, close=10.))
    dataset = store.import_frame(bars, dict(market="cn", asset_class="equity", data_type="bars",
        source="test", frequency="1d", timezone="UTC"), {"timestamp":"timestamp","secID":"symbol"})
    config = EvaluationConfig(train_end="2024-01-10", test_start="2024-01-11", test_end="2024-01-20")
    job = dict(dataset_id=dataset["id"], fields=["close"], evaluation=asdict(config))
    plan, raw = prepare(store, job)
    values = raw.pivot(index="timestamp", columns="symbol", values="close")
    factor = FactorLibrary(store).archive(Runtime().parse("close", {"close"}), values,
        {"config": job["evaluation"], "purpose": "selection_test"}, "test", dataset, input_plan=plan)
    assert factor["source_plan"]["auxiliary_sources"] == []


def test_stock_status_preserves_calendar_and_allows_st_exit(tmp_path):
    (tmp_path / "10_vendor_st_daily_by_year").mkdir()
    (tmp_path / "08_vendor_daily_trading_status" / "2024").mkdir(parents=True)
    (tmp_path / "10_vendor_st_daily_by_year" / "2024.csv").write_text(
        "tradeDate,secID,STflg\n2024-01-05,000001.XSHE,*ST\n", encoding="utf8")
    (tmp_path / "08_vendor_daily_trading_status" / "2024" / "2024-01-04.csv").write_text(
        "secID,isOpen\n000001.XSHE,0\n", encoding="utf8")
    days = pd.date_range("2024-01-02", periods=5, tz="Asia/Shanghai")
    raw = pd.DataFrame([{"symbol": symbol, "timestamp": t, "isOpen": 1, "close": 100. + t.day}
                        for t in days for symbol in ("000001.XSHE", "200001.XSHE", "920001.XBEI")])
    universe = StockUniverse({"root": str(tmp_path)}, Meter(Budget(memory_mb=2048)))
    active = universe.apply(raw, raw.timestamp.notna())
    assert universe.counts == {"eligible": 3, "st": 1, "suspended": 1, "b_shares": 5, "beijing": 5,
                               "unknown_market": 0, "inline_status": 4}
    config = EvaluationConfig(train_end="2023-12-29", test_start="2024-01-01", test_end="2024-01-07",
                              position_mode="long_only", execution_delay=1, holding_period=1, rebalance_interval=1)
    fields, execution = research_panels(active, ["close"], config, set())
    prices = fields["close"]
    assert list(prices.index) == list(days)
    assert prices.iloc[2:4, 0].isna().all()
    labels, _ = forward_labels(prices, 1, end=config.test_end)
    assert labels.iloc[1:].isna().all().all()
    report = backtest(prices, execution, config)
    # Shanghai Jan 5 at midnight is Jan 4 in UTC.
    assert len(report["trades"]) == 1 and pd.Timestamp(report["trades"][0]["exit"]) == days[3]


def test_current_ticker_resolves_to_stable_vendor_key(tmp_path):
    master = tmp_path / "master.csv"
    master.write_text("secID,ticker\n000043.XSHE,001914\n302132.XSHE,302132\n", encoding="utf8")
    mapping, ambiguous = symbol_index(master, Meter(Budget(memory_mb=2048)))
    assert mapping["001914"] == mapping["000043"] == "000043.SZ"
    assert mapping["302132"] == mapping["300114"] == "302132.SZ" and not ambiguous


def test_supplier_snapshots_skip_bad_dates_and_later_versions(monkeypatch):
    rows = pd.DataFrame({
        "symbol": ["000001.SZ"] * 5,
        "period_end": ["20241231", "20241231", "20241231", "20250331", "20250630"],
        "available_at": pd.to_datetime(["2025-02-24", "2025-02-24", "2025-03-05", "2025-04-24", "2025-04-22"], utc=True),
        "report_type": ["1", "5", "1", "1", "1"],
        "assets": [99, 100, 101, None, 200],
    })
    monkeypatch.setattr("minermaster.vendor_financial.read_batches", lambda *a, **kw: iter([rows]))
    record = {"fields": [{"mapped_to": "report_type"}]}
    diagnostics = Counter()
    snapshots = list(vendor_snapshots(None, record, ["assets"], ["000001.SZ"], rows.available_at.max(),
                                      Meter(Budget(memory_mb=2048)), 0, diagnostics))
    assert [r[2] for r in snapshots] == [100, None]
    assert diagnostics["invalid_date"] == 1 and diagnostics["later_or_lower_priority"] == 2
