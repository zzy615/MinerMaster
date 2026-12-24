from dataclasses import asdict

import pandas as pd
import pytest

from minermaster.evaluation import EvaluationConfig
from minermaster.research_input import prepare
from minermaster.resources import Budget, BudgetExceeded, Meter
from minermaster.store import Workspace
from minermaster.tasks import run_job


def sample(store):
    def publish(kind, rows, **metadata):
        return store.import_frame(pd.DataFrame(rows), dict(data_type=kind, asset_class="equity", market="cn",
                                  timezone="UTC", source="test", frequency="1d", **metadata), {"timestamp": "timestamp", "symbol": "symbol"})

    days = pd.date_range("2024-01-01", periods=12, tz="UTC")
    primary = publish("bars", [{"timestamp": day, "symbol": ticker, "close": 100 + i + j ** 2}
                                for i, day in enumerate(days) for j, ticker in enumerate("ABC")])
    financial = publish("financials", [{"timestamp": days[0], "available_at": when,
                                       "period_end": "2023-12-31", "symbol": "A", "profit": value}
                                      for when, value in [(days[0], 3.), (days[2] + pd.Timedelta(hours=12), 7.)]])
    baseline = publish("bars", [{"timestamp": day, "symbol": "INDEX", "close": 200 + i}
                                 for i, day in enumerate(days)], timestamp_semantics="bar_open")
    config = EvaluationConfig(horizon=1, train_end=str(days[5]), test_start=str(days[6]), test_end=str(days[-1]),
                              report_start="", report_end="")
    sources = [
        {"dataset_id": financial["id"], "version": financial["version"], "fields": {"profit": "eps"}, "time_match": "asof"},
        {"dataset_id": baseline["id"], "version": baseline["version"], "fields": {"close": "index_close"},
         "time_match": "exact", "symbol_map": {"B": "INDEX"}},
    ]
    return {"dataset_id": primary["id"], "dataset_version": primary["version"], "auxiliary_sources": sources,
            "fields": ["close", "eps", "index_close"], "engine": "random", "input_start": str(days[2]),
            "warmup_bars": 2, "evaluation": asdict(config), "max_candidates": 1, "seed": 2}, days


def test_point_in_time_budget_and_versions(tmp_path):
    store = Workspace(tmp_path)
    job, days = sample(store)
    preview, unused = prepare(store, job, materialize=False)
    plan, raw = prepare(store, job)
    assert unused is None and preview["auxiliary_sources"] == plan["auxiliary_sources"]
    assert len(raw) == 36 and plan["available_warmup_bars"] == 2
    a = raw[raw.symbol == "A"].set_index("timestamp")
    assert a.loc[days[2], "eps"] == 3 and a.loc[days[3], "eps"] == 7
    assert raw.loc[(raw.symbol == "B") & (raw.timestamp == days[1]), "index_close"].item() == 200
    assert raw.loc[raw.symbol != "B", "index_close"].isna().all()
    assert plan["auxiliary_sources"][1]["coverage"] == pytest.approx(1 / 3)
    job["auxiliary_sources"][0]["max_age_seconds"] = 86400
    revised, expired = prepare(store, job)
    assert revised["input_fingerprint"] != plan["input_fingerprint"]
    assert expired.loc[(expired.symbol == "A") & (expired.timestamp == days[2]), "eps"].isna().all()
    job["auxiliary_sources"][0]["version"] = "missing"
    with pytest.raises(ValueError, match="版本不可用"):
        prepare(store, job)


def test_invalid_keys_fields_and_combined_budget(tmp_path):
    store = Workspace(tmp_path)
    job, days = sample(store)
    source = job["auxiliary_sources"][1]
    source["symbol_map"] = {"B": "MISSING"}
    with pytest.raises(ValueError, match="不存在的标的"):
        prepare(store, job, materialize=False)
    source["symbol_map"] = {"B": "INDEX"}
    source["fields"]["close"] = "close"
    with pytest.raises(ValueError, match="别名冲突"):
        prepare(store, job, materialize=False)
    source["fields"]["close"] = "index_close"
    duplicate = store.import_frame(pd.DataFrame([
        {"timestamp": days[3], "symbol": "INDEX", "close": 100},
        {"timestamp": days[3], "symbol": "INDEX", "close": 101},
    ]), dict(data_type="bars", asset_class="equity", market="cn", timezone="UTC", source="test", frequency="1d"), {"timestamp": "timestamp", "symbol": "symbol"})
    source.update(dataset_id=duplicate["id"], version=duplicate["version"])
    with pytest.raises(ValueError, match="重复"):
        prepare(store, job, materialize=False)

    class SmallWorkingSet(Meter):
        def check(self, extra=0):
            if extra > 10000:
                raise BudgetExceeded("内存预算不足")

    with pytest.raises(BudgetExceeded, match="预计合并"):
        prepare(store, job, materialize=False, meter=SmallWorkingSet(
            Budget(batch_bytes=4096, parse_bytes=1024, record_bytes=1024),
        ))


def test_task_uses_auxiliary_fields_and_separates_pools(tmp_path, monkeypatch):
    store = Workspace(tmp_path)
    job, _ = sample(store)
    monkeypatch.setattr("minermaster.tasks.random_search", lambda *_: iter(["where(gt(eps,0),ts_sum(index_close,2),close)"]))
    pools = []
    for _ in range(2):
        task = store.put("task", {**job, "status": "queued"})
        run_job(str(tmp_path), task["id"])
        result = store.get("task", task["id"])
        assert result["status"] == "completed", result
        factor = store.get("factor", result["result_ids"][0])
        assert factor["source_plan"]["input_fingerprint"] == result["input_plan"]["input_fingerprint"]
        pools.append(factor["pool"])
        job["auxiliary_sources"][0]["max_age_seconds"] = 86400
    assert pools[0] != pools[1]
