from dataclasses import asdict

import pandas as pd
import pytest

from minermaster.evaluation import EvaluationConfig, clean_signal
from minermaster.folder_import import publish_folder
from minermaster.formula import Runtime, panels
from minermaster.library import FactorLibrary
from minermaster.ingestion import materialize
from minermaster.research_input import prepare
from minermaster.research_run import formula_values
from minermaster.resources import Budget, Meter
from minermaster.store import Workspace


def files(root):
    folder = root / "daily_data" / "04_industry" / "01_local_industry_dummies"
    folder.mkdir(parents=True)
    master = root / "master.csv"
    master.write_text("secID\n000001.XSHE\n000002.XSHE\n000003.XSHE\n000004.XSHG\n000004.XSHE\n", encoding="utf8")
    for day in pd.date_range("2024-01-02", periods=16):
        name = day.date().isoformat()
        stamp = day.strftime("%Y%m%d")
        (folder / f"{name}.csv").write_text(
            f"ticker,tradeDate,Banks,BasicChemicals,industryID1\n"
            f"1,{stamp},1,,Banks\n000002,{stamp},1,,Banks\n000003,{stamp},0,1,BasicChemicals\n",
            encoding="utf8")
    evidence = root / "evidence.csv"
    evidence.write_text(
        "symbol,effective_date,effective_until,taxonomy,industryID1,available_at,revision,reference\n"
        "000001.XSHE,2024-01-02,2024-01-07,sw_legacy,Banks,2024-01-02T14:59:00+08:00,r1,history\n"
        "000002.XSHE,2024-01-02,2024-01-07,sw_legacy,Banks,2024-01-02T14:59:00+08:00,r1,history\n"
        "000002.XSHE,2024-01-02,2024-01-07,sw_legacy,Banks,2024-01-03T20:00:00+08:00,r2,history\n"
        "000003.XSHE,2024-01-02,2024-01-07,sw2021,BasicChemicals,2024-03-03T14:00:00+08:00,r1,backfill\n",
        encoding="utf8")
    return folder, master, evidence


def register(store, folder, master, evidence=None, mode="external"):
    budget = Budget.for_local_read(seconds=None)
    return publish_folder(store, str(folder), budget=budget, meter=Meter(budget), publication_id=None,
                          progress=lambda _: None, mode=mode,
                          industry={"security_master": str(master), **({"evidence_path": str(evidence)} if evidence else {})})


@pytest.mark.parametrize("mode", ["external", "managed"])
def test_industry_import_alignment_and_runtime(tmp_path, mode):
    folder, master, evidence = files(tmp_path)
    store = Workspace(tmp_path / "w")
    record = register(store, folder, master, evidence, mode)
    assert record["folder_import"]["industry_quality"]["rows"] == 48
    assert record["industry_evidence"]["sha256"]
    assert {x["mapped_to"] for x in record["fields"]} == {"industryID1", "taxonomy", "timestamp", "symbol", "source_ticker"}
    bars = store.import_frame(pd.DataFrame([
        {"timestamp": stamp, "symbol": symbol, "close": close}
        for stamp in pd.date_range("2024-01-02", periods=16, tz="Asia/Shanghai")
        for symbol, close in [("000001.XSHE", 2.), ("000002.XSHE", 4.), ("000003.XSHE", 8.), ("000801", 9.)]
    ]), dict(data_type="bars", asset_class="equity", market="cn", timezone="Asia/Shanghai",
             source="test", frequency="1d"), {"timestamp": "timestamp", "symbol": "symbol"})
    config = EvaluationConfig(train_end="2024-01-09", validation_start="2024-01-10", validation_end="2024-01-12",
                              test_start="2024-01-13", test_end="2024-01-17", timezone="Asia/Shanghai")
    source = {"dataset_id": record["id"], "version": record["version"], "fields": {"industryID1": "sector"},
              "time_match": "asof"}
    task = {"dataset_id": bars["id"], "engine": "minermaster", "fields": ["close", "sector"],
            "all_symbols": True, "input_start": "2024-01-01", "warmup_bars": 0,
            "evaluation": asdict(config), "research": {"version": 4}, "auxiliary_sources": [source]}
    plan, raw = prepare(store, task)
    diagnostic = plan["auxiliary_sources"][0]
    assert diagnostic["verified_rows"] == 12
    assert diagnostic["structural_rows"] == 24
    assert diagnostic["unmapped_rows"] == 8
    assert raw.loc[raw.symbol == "000003.XSHE", "sector"].isna().all()
    assert raw.loc[(raw.symbol == "000001.XSHE") & raw.timestamp.ge("2024-01-07 16:00:00+00:00"), "sector"].isna().all()
    runtime = Runtime(store)
    matrices = panels(raw, task["fields"])
    definition = runtime.parse("cs_group_rank(close,sector)", matrices, categorical={"sector"})
    signal = clean_signal(formula_values(runtime, definition, matrices, matrices["close"], Meter(Budget()), {"sector"}))
    assert signal.iloc[0].loc[["000001.XSHE", "000002.XSHE"]].tolist() == [.5, 1.]
    assert signal["000003.XSHE"].isna().all()
    source["industry_mode"] = "exploration"
    expanded, _ = prepare(store, task)
    assert expanded["input_fingerprint"] != plan["input_fingerprint"]
    assert expanded["auxiliary_sources"][0]["matched_rows"] == 24
    factor = store.put("factor", {"status": "candidate", "exploratory_industry": True})
    assert FactorLibrary(store).admit(factor["id"])["decision"]["reason"] == "exploratory_industry"


@pytest.mark.parametrize(("row", "reason"), [
    ("000001,20240102,1,,Banks", "duplicate_keys"),
    ("2,20240102,0,,Banks", "bad_dummies"),
    ("4,20240102,1,,Banks", "ambiguous"),
    ("987654,20240102,1,,Banks", "unmapped"),
    ("2,20240103,1,,Banks", "bad_dates"),
])
def test_invalid_industry(tmp_path, row, reason):
    folder, master, _ = files(tmp_path)
    file = folder / "2024-01-02.csv"
    file.write_text("ticker,tradeDate,Banks,BasicChemicals,industryID1\n1,20240102,1,,Banks\n" + row + "\n", encoding="utf8")
    store = Workspace(tmp_path / "w")
    record = register(store, folder, master)
    assert record["folder_import"]["industry_quality"][reason] >= 1
    first = materialize(store, record, Meter(Budget()), start="2024-01-01", end="2024-01-02")
    assert len(first) == (0 if reason == "duplicate_keys" else 1)


def test_exploratory_frozen_task_reports_without_admission(tmp_path, monkeypatch):
    import json
    import httpx
    from minermaster.group_reports import compute_group_report
    from minermaster.llm import DeepSeek
    from minermaster.research_run import independent_report
    from minermaster.tasks import run_job

    folder = tmp_path / "daily_data" / "04_industry" / "01_local_industry_dummies"
    folder.mkdir(parents=True)
    master = tmp_path / "master.csv"
    symbols = [f"{i:06d}.XSHE" for i in range(1, 8)]
    master.write_text("secID\n" + "\n".join(symbols), encoding="utf8")
    bars = []
    for i, day in enumerate(pd.date_range("2024-01-01", periods=55, tz="Asia/Shanghai")):
        rows = ["ticker,tradeDate,Banks,Utilities,industryID1"]
        for j, symbol in enumerate(symbols):
            bars.append({"timestamp": day, "symbol": symbol, "close": 50 + (j + 1) * (j + i) + (i + 2*j) % 6})
            if j < 6:
                group = "1,0,Banks" if j < 3 else "0,1,Utilities"
                rows.append(f"{j + 1},{day.strftime('%Y%m%d')},{group}")
        (folder / f"{day.date().isoformat()}.csv").write_text("\n".join(rows) + "\n", encoding="utf8")
    store = Workspace(tmp_path / "w")
    industry = register(store, folder, master)
    prices = store.import_frame(pd.DataFrame(bars), dict(data_type="bars", asset_class="equity", market="cn",
        timezone="Asia/Shanghai", source="test", frequency="1d"), {"timestamp": "timestamp", "symbol": "symbol"})
    evaluation = asdict(EvaluationConfig(train_end="2024-01-18", validation_start="2024-01-19",
        validation_end="2024-02-03", test_start="2024-02-04", test_end="2024-02-23"))
    source = {"dataset_id": industry["id"], "version": industry["version"], "fields": {"industryID1": "sector"},
              "industry_mode": "exploration", "time_match": "asof"}
    job = store.put("task", {"dataset_id": prices["id"], "engine": "minermaster", "idea": "group test",
        "status": "queued", "fields": ["close", "sector"], "auxiliary_sources": [source],
        "input_start": "2023-12-31", "evaluation": evaluation, "max_calls": 1, "max_candidates": 1,
        "warmup_bars": 3, "research": {"version": 4, "horizons": [1], "fixed_horizon": 1}})
    preview, _ = prepare(store, {**job, "auxiliary_sources": [{**source, "industry_mode": "strict"}]},
                         materialize=False)
    coverage = preview["auxiliary_sources"][0]
    assert coverage["structural_rows"] > 0 and coverage["verified_rows"] == coverage["matched_rows"] == 0
    assert coverage["blocked"] and not coverage["evidence_available"]
    assert preview["read_metrics"]["written_bytes"] == 0
    monkeypatch.setenv("DEEPSEEK_API_KEY", "replay")
    requests = []

    def transport(request):
        context = json.loads(json.loads(request.content)["messages"][1]["content"])
        assert "cs_group_demean" in {row["name"] for row in context["operators"]}
        assert not any(needle in request.content for needle in (b"Utilities", b"Banks", b"000001", b"2024-01-18"))
        requests.append(context)
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps({
            "hypothesis": "group", "branches": [{"name": "bank", "expression": "cs_group_demean(ts_mean(close,2),sector)"}],
            "operator_candidates": [{"name": "local_mad", "kernel": "rolling_mad", "max_window": 24}],
        })}}]})

    with httpx.Client(transport=httpx.MockTransport(transport)) as client:
        monkeypatch.setattr("minermaster.tasks.DeepSeek", lambda *args, **kwargs: DeepSeek(*args, client=client, **kwargs))
        run_job(str(store.root), job["id"])
    task = store.get("task", job["id"])
    assert task["status"] == "completed" and len(task["result_ids"]) == 1, task
    factor = store.get("factor", task["result_ids"][0])
    assert factor["decision"]["reason"] == "exploratory_industry"
    assert not store.list("memory") and not store.list("operator") and len(requests) == 1
    assert task["validation_plan"]["auxiliary_sources"][0]["total_rows"] < 150
    meter = Meter(Budget())
    report = independent_report(store, factor["id"], meter)
    assert report["report"]["purpose"] == "independent_test"
    assert report["report"]["excluded_missing_signals"] > 0 and not report.get("evidence")
    assert compute_group_report(store, factor["id"], report["id"], meter)["curves"]
    assert not store.list("admission")
