import json
import random
import sqlite3
from dataclasses import asdict

import pandas as pd
import pytest

from minermaster.auxiliary import attach_sources, sources_for
from minermaster.evaluation import EvaluationConfig, clean_signal, evaluate
from minermaster.financial import financial_preview
from minermaster.folder_import import publish_folder
from minermaster.formula import Runtime
from minermaster.ingestion import read_batches
from minermaster.research_run import replay_frozen, stage_panels
from minermaster.resources import Budget, Meter
from minermaster.store import Workspace


def write_table(root, table, rows):
    folder = root / table / "2024"
    folder.mkdir(parents=True)
    pd.DataFrame(rows).to_parquet(folder / "sample.parquet", index=False)
    return folder.parent


def register(store, folder, name, evidence=None, mode="external", fields=None):
    budget = Budget.for_local_read()
    return publish_folder(store, str(folder), budget=budget, meter=Meter(budget),
                          publication_id=name * 32, progress=lambda _: None, mode=mode, fields=fields,
                          financial={"confirmed": True, "evidence_path": str(evidence) if evidence else None})


def test_fin_folder(tmp_path):
    root = tmp_path / "14_financials"
    income = write_table(root, "01_tushare_income", [
        {"ts_code": "000001.SZ", "end_date": "20240331", "ann_date": "20240425",
         "f_ann_date": "20240426", "report_type": "1", "revenue": 20},
        {"ts_code": "000002.SZ", "end_date": "20240331", "ann_date": "20240425",
         "f_ann_date": "invalid", "report_type": "1", "revenue": 10},
    ])
    indicator = write_table(root, "04_tushare_fina_indicator", [
        {"ts_code": "000001.SZ", "end_date": "20240331", "ann_date": "20240426", "roe": 0},
    ])
    write_table(root, "06_tushare_fina_mainbz", [{"ts_code": "000001.SZ", "end_date": "20240331"}])
    write_table(root, "07_tushare_disclosure_date", [{"ts_code": "000001.SZ", "end_date": "20240331"}])
    meter = Meter(Budget.for_local_read())
    preview = {t["table"]: t for t in financial_preview(root, meter)["tables"]}
    assert preview[income.name]["report_types"] == {"1": 2}
    assert preview[income.name]["invalid_dates"] == 1
    assert preview[income.name]["date_samples"][0]["available_at"] == "2024-04-26T16:00:00+00:00"
    assert preview["06_tushare_fina_mainbz"]["reason"] and preview["07_tushare_disclosure_date"]["reason"]
    store = Workspace(tmp_path / "w")
    originals = list(root.rglob("*.parquet"))
    before = [p.read_bytes() for p in originals]
    for name, folder, field, mode in (("a", income, "revenue", "external"), ("b", indicator, "roe", "managed")):
        record = register(store, folder, name, mode=mode, fields=[field])
        assert record["financial_profile"] == folder.name and record["financial_evidence"] is None
        sample = next(read_batches(store, record, Meter(Budget.for_local_read()), [field, "available_at"]))
        assert sample.iloc[0].available_at == pd.Timestamp("2024-04-26T16:00:00Z")
    assert len(store.list("dataset")) == 2
    assert [p.read_bytes() for p in originals] == before


def test_financial_import_queues_and_recovers_automatic_fill(tmp_path):
    from minermaster.data_jobs import DataJobs
    from minermaster.financial_import import BALANCE, INDICATOR, schedule
    from minermaster.financial_imputation import BASE
    from minermaster.resources import ResourcePool

    root = tmp_path / "14_financials"
    indicators, balances = [], []
    rng = random.Random(17)
    for year in (2022, 2023, 2024):
        for i in range(144 if year < 2024 else 1):
            common = {"ts_code": f"{600000 + i}.SH", "end_date": f"{year}0331", "ann_date": f"{year}0426"}
            data = {field: rng.uniform(1, 10) for field in BASE}
            data["roe"] = data["roa"] + 2 * data["netprofit_margin"] + rng.random() if year < 2024 else None
            indicators.append({**common, **data})
            balances.append({**common, "f_ann_date": common["ann_date"], "report_type": "1", "comp_type": "1"})
    folders = {INDICATOR: write_table(root, INDICATOR, indicators), BALANCE: write_table(root, BALANCE, balances)}
    store = Workspace(tmp_path / "w")
    jobs = DataJobs(store, ResourcePool(limit_mb=2048))
    try:
        def publish_table(profile):
            params = {"folder": str(folders[profile]), "mode": "managed", "financial": {"confirmed": True}}
            job = jobs.submit("publish_folder", params)
            return jobs.wait(job["id"])

        first = publish_table(INDICATOR)
        assert first["imputation"] == {"status": "waiting", "profile": BALANCE}
        second = publish_table(BALANCE)
        link = second["imputation"]
        assert link["source_ids"] == [first["dataset_id"], second["dataset_id"]]
        result = jobs.wait(link["job_id"])
        assert result["filled_cells"] == result["published_fills"] == 1
        assert store.path(result["audit"] + "/filled_cells.csv").is_file()
        derived = store.get("dataset", result["dataset_id"])
        assert [source["id"] for source in derived["parent"]["sources"]] == link["source_ids"]
        rows = store.read(derived["id"])
        scored = rows.loc[rows.period_end.eq("2024-03-31"), "roe"]
        assert len(scored) == 1 and scored.notna().all()
        with store.connect(immediate=True) as db:
            assert schedule(store, store.get("dataset", second["dataset_id"], db), db)["status"] == "reused"
            job = store.get("data_job", link["job_id"], db)
            store.put("data_job", {**job, "status": "interrupted"}, db)
        jobs.retry(link["job_id"])
        assert jobs.wait(link["job_id"])["dataset_id"] == result["dataset_id"]
        assert sum("financial_imputation" in record for record in store.list("dataset")) == 1
    finally:
        jobs.close()


def test_fin_originals(tmp_path):
    table = "01_tushare_income"
    root = tmp_path / "14_financials"

    def row(period, announced, kind, revenue):
        return {"ts_code": "000001.SZ", "end_date": period, "f_ann_date": announced,
                "ann_date": announced, "report_type": kind, "revenue": revenue}

    folder = write_table(root, table, [
        row("20240331", "20240426", "1", 999),
        row("20240331", "20240426", "5", 90),
        row("20240331", "20240426", "11", 100),
        row("20240331", "20240426", "5", 100),
        row("20240331", "20240426", "1", 100),
        row("20240930", "20241025", "1", 260),
        row("20240630", "20241101", "1", 180),
        row("20241231", "20250401", "1", 888),
    ])
    proofs = tmp_path / "proof.jsonl"
    proofs.write_text("\n".join(json.dumps({"table": table, "symbol": "000001.SZ", "period_end": period,
        "published_on": announced, "kind": "filing", "reference": f"original-{period}", "version": "initial",
        "values": {"revenue": amount}}) for period, announced, amount in (
            ("2024-03-31","2024-04-26",100), ("2024-09-30","2024-10-25",260), ("2024-06-30","2024-11-01",180))),
        encoding="utf-8")
    store = Workspace(tmp_path / "w")
    record = register(store, folder, "c", proofs)
    assert record["financial_evidence"]["counts"] == {
        "value_mismatch": 2, "excluded_type": 1, "verified": 3, "duplicate": 1, "unverified": 1,
    }
    index = store.path(record["path"]) / record["financial_evidence"]["index"]
    with sqlite3.connect(index) as db:
        kind, origins = db.execute("SELECT report_type,origins FROM original WHERE period='2024-03-31'").fetchone()
    assert kind == "5" and json.loads(origins)["revenue"]["report_type"] == "5"
    cfg = {"dataset_id": record["id"], "version": record["version"], "time_match": "asof",
           "fields":{"revenue": "sales", "revenue__quarter": "quarter"}}
    primary = {"id": "prices", "version": "prices", "data_type": "bars", "fields": []}
    dates = pd.to_datetime(["2024-04-26", "2024-04-29", "2024-10-28", "2024-11-04", "2025-04-02"], utc=True)
    raw = pd.DataFrame({"symbol": "000001.XSHE", "timestamp": dates})
    plan = {"symbols": ["000001.XSHE"], "estimated_bytes": 0,
            "effective_range": {"first": dates[0].isoformat()}}
    summaries = attach_sources(store, raw, sources_for(store, {"auxiliary_sources": [cfg]}, primary),
                               Meter(Budget()), plan, True)
    assert raw.sales.fillna(-1).tolist() == [-1, 100, 260, 260, 260]
    assert raw.quarter.fillna(-1).tolist() == [-1, 100, -1, 80, 80]
    assert summaries[0]["field_matches"] == {"sales": 4, "quarter": 3}
    assert summaries[0]["mapped_symbols"] == 1

    market_dates = pd.date_range("2024-04-25", "2024-11-07", tz="UTC")
    price = store.import_frame(pd.DataFrame({"symbol": "000001.XSHE", "timestamp": market_dates,
        "close": range(100, 100 + len(market_dates))}),
        {"market": "cn", "asset_class": "equity", "frequency": "1d", "data_type": "bars",
         "source": "synthetic", "timezone": "UTC"}, {"timestamp": "timestamp", "symbol": "symbol"})
    dates_cfg = EvaluationConfig(train_end="2024-07-01", validation_start="2024-07-03",
        validation_end="2024-09-30", test_start="2024-10-02", test_end="2024-11-07")
    job = {"dataset_id": price["id"], "dataset_version": price["version"], "engine": "random",
           "fields": ["close", "sales"], "auxiliary_sources": [{**cfg, "fields": {"revenue": "sales"}}],
           "input_start": "2024-04-25", "warmup_bars": 0, "research": {"horizons": [5]},
           "evaluation": asdict(dates_cfg)}
    definition = Runtime(store).parse("sales", job["fields"])
    frozen = store.put("frozen_research", {"task": job, "expression": "sales",
        "operator_versions": definition.versions, "formula_id": definition.id})
    _, training = stage_panels(store, job, "training", Meter(Budget()))
    assert training["sales"].loc["2024-04-26"].isna().all()
    assert training["sales"].loc["2024-07-01"].iloc[0] == 100
    _, test_output, _, _, _ = replay_frozen(store, frozen, "test", Meter(Budget()))
    assert test_output.attrs["preserve_missing"]
    assert test_output.loc["2024-10-02"].iloc[0] == 100
    assert test_output.loc["2024-10-28"].iloc[0] == 260
    assert test_output.loc["2024-11-04"].iloc[0] == 260

    unverified = register(store, folder, "d")
    cfg.update(dataset_id=unverified["id"], version=unverified["version"])
    source = sources_for(store, {"auxiliary_sources": [cfg]}, primary)
    assert attach_sources(store, raw, source, Meter(Budget()), plan, False)[0]["blocked"]
    with pytest.raises(ValueError, match="首发证据覆盖不足"):
        attach_sources(store, raw, source, Meter(Budget()), plan, True)


def test_fin_indicator_proof(tmp_path):
    table = "04_tushare_fina_indicator"
    folder = write_table(tmp_path / "14_financials", table, [
        {"ts_code": "000001.SZ", "end_date": "20240331", "ann_date": "20240426", "roe": 0},
        {"ts_code": "000002.SZ", "end_date": "20240331", "ann_date": "20240426", "roe": 0},
        {"ts_code": "000003.SZ", "end_date": "20240331", "ann_date": "20240426", "roe": 0},
    ])
    proof = tmp_path / "evidence.jsonl"
    row = {"table": table, "period_end": "2024-03-31", "published_on": "2024-04-26", "kind": "filing",
           "reference": "source", "version": "original", "values": {"roe": 0}}
    proof.write_text("\n".join(json.dumps(item) for item in (
        {**row, "symbol": "000001.SZ"},
        {**row, "symbol": "000002.SZ"},
        {**row, "symbol": "000002.SZ", "version": "different", "values": {"roe": 7}},
    )), encoding="utf-8")
    store = Workspace(tmp_path / "w")
    original = register(store, folder, "e", proof, fields=["roe"])
    assert original["financial_evidence"]["counts"] == {"verified": 1, "conflicting_proof": 1, "unverified": 1}


def test_missing_financial_signal_is_distinct_from_zero():
    index = pd.date_range("2024-01-01", periods=9, tz="UTC")
    prices = pd.DataFrame({"A": range(10, 19), "B": range(20, 29), "C": range(30, 39)}, index=index)
    signal = pd.DataFrame({"A": float("nan"), "B": 0., "C": 1.}, index=index)
    signal.attrs["preserve_missing"] = True
    clean = clean_signal(signal)
    assert clean.A.isna().all() and clean.B.eq(0).all()
    cfg = EvaluationConfig(train_end="2023-12-31", test_start="2024-01-01", test_end="2024-01-09",
                           horizon=1, rebalance_interval=1, holding_period=1, position_mode="long_only")
    report = evaluate(signal, prices, cfg, aligned=True)
    assert report["fill_count"] == 0 and report["excluded_missing_signals"] == 9
    assert report["strategy"]["trades"]
    assert {t["symbol"] for t in report["strategy"]["trades"]} == {"C"}
