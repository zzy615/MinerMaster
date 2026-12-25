from dataclasses import asdict
import json

import httpx
import pandas as pd
import numpy as np
import pytest

from minermaster.evaluation import EvaluationConfig
from minermaster.fundamental import classify, settings
from minermaster.fundamental_report import sample
from minermaster.llm import DeepSeek
from minermaster.group_reports import compute_group_report
from minermaster.research_input import prepare
from minermaster.research_protocol import ResearchProtocol
from minermaster.research_run import independent_report
from minermaster.resources import Meter, Budget
from minermaster.store import Workspace
from minermaster.tasks import run_job

BRANCHES = {
    "quality": "cs_rank(fin_delta(roe,4))",
    "valuation": "div(fin_ttm(revenue),marketValue)",
    "event": "fin_decay(fin_delta(roe,4),20)",
    "fusion": "mul(cs_rank(roe),cs_rank(ts_delta(close,3)))",
}


def fixture(store, future=0):
    rng = np.random.default_rng(75)
    symbols = [f"{i:06d}.SZ" for i in range(1, 13)]
    dates = pd.bdate_range("2023-01-02", "2023-07-31", tz="UTC")
    bars = pd.MultiIndex.from_product([dates, symbols], names=["timestamp", "symbol"]).to_frame(index=False)
    bars["close"] = rng.uniform(10, 30, len(bars))
    bars.loc[bars.timestamp >= "2023-05-01", "close"] += future
    bars["marketValue"] = bars.close * 1000
    meta = dict(asset_class="equity", market="cn", frequency="1d", source="fixture", timezone="UTC")
    mapping = {"symbol": "symbol", "timestamp": "timestamp"}
    main = store.import_frame(bars, dict(meta, data_type="bars", timestamp_semantics="bar_close"), mapping)
    sources = []
    for table, field in [("01_tushare_income", "revenue"), ("04_tushare_fina_indicator", "roe")]:
        data = []
        for q, period in enumerate(pd.date_range("2020-03-31", "2023-06-30", freq="QE", tz="UTC")):
            for i, symbol in enumerate(symbols):
                stamp = period + pd.Timedelta(days=31+i)
                value = (1+q%4) * (q*i+100+rng.normal()) + (future if stamp >= pd.Timestamp("2023-05-01", tz="UTC") else 0)
                data.append([symbol, stamp, stamp, period.strftime("%Y%m%d"), value])
        frame = pd.DataFrame(data, columns=["symbol", "timestamp", "available_at", "period_end", field])
        source = store.import_frame(frame, dict(meta, data_type="financials", financial_profile=table,
                                                timestamp_semantics="available_at"), mapping)
        sources.append(dict(dataset_id=source["id"], version=source["version"], fields={field: field},
                            financial_mode="vendor_disclosure", time_match="asof"))
    config = EvaluationConfig(train_end="2023-02-28", validation_start="2023-03-01", validation_end="2023-04-28",
                              test_start="2023-05-01", test_end="2023-06-30", report_start="2023-07-01",
                              report_end="2023-07-31", schedule="staggered", commission_bps=3)
    return dict(engine="minermaster", dataset_id=main["id"], input_start="2023-01-02", idea="quality",
                fields=["roe", "revenue", "marketValue", "close"], max_candidates=4, active_branch_limit=2,
                max_calls=1, rounds=1, evaluation=asdict(config), research=dict(version=4, horizons=[1, 3]),
                auxiliary_sources=sources, status="queued",
                fundamental={k: dict(horizons=[1, 2] if k == "event" else [1, 3]) for k in BRANCHES})


def test_classification():
    plan = dict(schema={"roe": {"kind": "ratio"}, "revenue": {"kind": "flow"}},
                caps={"marketValue": 1}, market=["close"], enabled=BRANCHES)
    for direction, expression in BRANCHES.items():
        assert classify(expression, plan)["direction"] == direction
    assert classify("mask(close,gt(cs_rank(roe),0.7))", plan)["components"]["financial"] == "cs_rank(roe)"
    assert classify("add(mul(roe,0.6),mul(close,0.4))", plan)["direction"] == "fusion"
    for expr in ("ts_delta(close,3)", "div(roe,marketValue)", "div(revenue,marketValue)", "fin_ttm(roe)"):
        with pytest.raises(ValueError):
            classify(expr, plan)
    with pytest.raises(ValueError):
        classify(BRANCHES["valuation"], plan, "fusion")


def test_eligibility():
    job = dict(engine="minermaster", input_start="2023-01-01", fields=["roe", "close"],
               fundamental={"quality": {}, "valuation": {}})
    primary = dict(frequency="1d", asset_class="equity", fields=[dict(mapped_to="close")])
    sources = [(dict(id="f", version="f", data_type="financials", financial_profile="04_tushare_fina_indicator"), dict(fields={"roe": "roe"}))]
    cfg = EvaluationConfig(train_end="2023-02-01", validation_start="2023-02-02", validation_end="2023-02-28")
    plan = settings(job, primary, sources, cfg, ResearchProtocol(version=4))
    assert plan["enabled"]["quality"]["weight"] == 1 and "valuation" in plan["unavailable"]
    with pytest.raises(ValueError):
        settings(job, primary, sources, cfg, ResearchProtocol(version=4, fixed_horizon=1))


@pytest.mark.parametrize("version,auto", [(4,False),(5,False),(5,True)])
def test_four_directions_and_isolation(tmp_path, monkeypatch, version, auto):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "offline")
    requests = []

    def reply(request):
        context = json.loads(json.loads(request.content)["messages"][1]["content"])
        assert set(context) == {"idea", "fields", "operators"}
        assert not any(marker in str(context) for marker in ("000001.SZ", "2023-05", "peak_rss", "catalog.sqlite"))
        requests.append(context)
        branches = [dict(name=k, direction=k, expression=e) for k, e in BRANCHES.items()]
        payload = dict(hypothesis="quality", branches=branches)
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(payload)}}]})

    snapshots = []
    with httpx.Client(transport=httpx.MockTransport(reply)) as client:
        monkeypatch.setattr("minermaster.tasks.DeepSeek", lambda *a, **kw: DeepSeek(*a, client=client, **kw))
        for future in (0, 100):
            store = Workspace(tmp_path / str(future))
            job = fixture(store, future)
            if version == 5:
                job["research"].update(version=5, tune_parameters=True, selection_version=int(auto))
                job["evaluation"].update(validation_start="", validation_end="", train_end="2023-04-28")
            plan, _ = prepare(store, job, materialize=False)
            assert set(plan["fundamental"]["enabled"]) == BRANCHES.keys()
            task = store.put("task", job)
            run_job(str(store.root), task["id"])
            task = store.get("task", task["id"])
            assert task["status"] == "completed", task.get("error")
            if version == 5:
                assert "validation_plan" not in task
                assert task["input_plan"]["end"] == "2023-04-28"
            if auto:
                evidence = []
                for node in store.list("node"):
                    ev = node.get("training_choice")
                    if ev and ev.get("h"):
                        key = node["fundamental"]["direction"]
                        assert [p["h"] for p in ev["points"]] == list(range(1,3 if key=="event" else 4))
                        evidence.append((key,ev,node["score"]))
                assert evidence and store.list("memory") and store.list("schedule")
                snapshots.append((evidence,[(s["direction"],s["reward"]) for s in store.list("schedule")],
                                  [(m["pattern"],m.get("expression")) for m in store.list("memory")]))
                continue
            if version == 5:
                rows = store.list("training_candidate")
                outcomes = [m["pattern"] for m in store.list("memory")]
                assert outcomes.count("success") == 3 and outcomes.count("failure") == 1
                assert len(rows) == 4
                assert {r["id"] for r in rows if r["state"]=="active"} == set(task["result_ids"])
                rejected, = [r for r in rows if r["state"]=="filtered"]
                assert abs(rejected["ic"]) < .015
                assert not store.get("factor", rejected["id"]).get("freeze_id")
                assert all(len(r["blocks"])==4 for r in rows)
            assert len(task["result_ids"]) == (3 if version==5 else 4), [(r.get("error"), r.get("validation_error")) for r in store.list("node")]
            frozen = [store.get("frozen_research", i) for i in task["result_ids"]]
            snapshots.append(([(r["direction"], r["reward"]) for r in store.list("schedule")],
                              [(r["expression"], r["task"]["evaluation"]) for r in frozen]))
            if future:
                continue
            for item in frozen:
                factor = store.get("factor", item["id"])
                assert factor["report"]["purpose"] == ("training" if version == 5 else "validation")
                direction = factor["fundamental"]["direction"]
                assert item["task"]["research"]["horizons"] == job["fundamental"][direction]["horizons"]
                meter = Meter(Budget(memory_mb=2048))
                report = independent_report(store, item["id"], meter)["report"]
                assert report["ic_decay"]["points"][0]["lag"] == 1
                trace = report["financial_trace"]
                assert trace["phase"] == "test" and trace["events"] > 0
                assert sample(store, factor, "test", trace["first_symbol"], trace["first_day"])["details"]
                if direction == "fusion":
                    group = compute_group_report(store, item["id"], None, meter)
                    assert len(group["curves"]) == 5
                    assert "financial_trace" not in group["input_plan"]
                    rows = report["comparison"]
                    assert len(rows) == 3 and len({row["samples"] for row in rows}) == 1
                    assert all(len(row["group_returns"]) == 5 for row in rows)
                    before = store.get("factor", item["id"])["decision"]
                    independent_report(store, item["id"], meter, purpose="report_only")
                    assert store.get("factor", item["id"])["decision"] == before
    assert snapshots[0] == snapshots[1] and requests[0] == requests[1]
