from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from minermaster.api import create_app
from minermaster.evaluation import EvaluationConfig
from minermaster.formula import Runtime
from minermaster.library import FactorLibrary, RHO
from minermaster.store import Workspace


def candidate(store, ic, fitness, reverse=False, **performance):
    cfg = EvaluationConfig(train_end="2023-12-31", test_start="2024-01-01", test_end="2024-02-01")
    values = pd.DataFrame([[1., 2., 3., 4., 5.]] * 10, columns=list("ABCDE"), index=pd.date_range("2024-01-01", periods=10, tz="UTC"))
    if reverse:
        values = -values
    definition = Runtime().parse("close", {"close"})
    metrics = dict(sharpe=1.01, calmar=1.51, winning_rate=.551, max_dd=.249, fitness=fitness)
    metrics.update(performance)
    report = {"purpose": "selection_test", "ic": ic, "config": asdict(cfg), "strategy": metrics}
    return FactorLibrary(store).archive(definition, values, report, "test-task", {"id": "dataset", "version": "v1", "asset_class": "equity"})


def test_negative_ic_below_pool_mean_can_replace(tmp_path):
    store = Workspace(tmp_path)
    lib = FactorLibrary(store)
    first = lib.admit(candidate(store, .04, 1)["id"])
    assert first["status"] == "active"
    mirror = lib.admit(candidate(store, -.03, 2, reverse=True)["id"])
    assert mirror["decision"]["correlations"][first["id"]] == pytest.approx(1)
    assert mirror["status"] == "active"
    assert store.get("factor", first["id"])["replaced_by"] == mirror["id"]
    tied = lib.admit(candidate(store, .06, 2)["id"])
    assert tied["status"] == "rejected"
    assert store.get("factor", mirror["id"])["status"] == "active"
    assert RHO == .7


@pytest.mark.parametrize("ic", [.01499999, .015, -.015])
def test_fixed_ic_boundary_on_empty_pool(tmp_path, ic):
    store = Workspace(tmp_path)
    result = FactorLibrary(store).admit(candidate(store, ic, 1)["id"])
    assert result["status"] == "rejected"
    decision = result["decision"]
    assert decision["reason"] == "ic_below_threshold"
    assert decision["ic_threshold"] == .015 and decision["ic_threshold_source"] == "fixed"
    assert decision["checks"]["ic"] == "failed"


@pytest.mark.parametrize("metric,value", [
    ("sharpe", .75), ("calmar", 1), ("winning_rate", .50),
    ("max_dd", .30), ("calmar", None), ("winning_rate", None),
])
def test_performance_thresholds(tmp_path, monkeypatch, metric, value):
    store = Workspace(tmp_path)
    lib = FactorLibrary(store)
    new = candidate(store, .02, 2, **{metric: value})
    assert lib.admit(new["id"])["decision"]["checks"]["correlation"] == "not_applicable"
    old = lib.admit(candidate(store, .03, 1)["id"])
    assert old["status"] == "active"
    monkeypatch.setattr(lib, "_values", lambda *_: pytest.fail("绩效失败不应读取因子值"))
    decision = lib.admit(new["id"])["decision"]
    assert decision["reason"] == "performance_thresholds"
    assert decision["performance"][metric]["value"] == value
    assert [key for key, item in decision["performance"].items() if item["status"] == "failed"] == [metric]
    assert set(decision["checks"].values()) == {"not_run"}


def test_correlation_boundary(tmp_path, monkeypatch):
    store = Workspace(tmp_path)
    lib = FactorLibrary(store)
    lib.admit(candidate(store, .03, 1)["id"])
    monkeypatch.setattr(lib, "similarity", lambda *_: .7)
    decision = lib.admit(candidate(store, .03, 0)["id"])["decision"]
    assert decision["accepted"] and decision["checks"] == {
        "ic": "passed", "correlation": "passed", "fitness": "not_applicable",
    }


def test_relaxed_gates_apply_to_new_decisions_only(tmp_path):
    store = Workspace(tmp_path)
    lib = FactorLibrary(store)
    existing = candidate(store, .016, 2)
    decision = {"accepted": False, "rule_version": "4", "ic_threshold": .02}
    store.put("factor", {**existing, "status": "rejected", "admission_mode": "test", "decision": decision})
    assert lib.admit(existing["id"])["decision"] == decision
    new = candidate(store, .016, 2, sharpe=.8, calmar=1.1, winning_rate=.51, max_dd=.28)
    accepted = lib.admit(new["id"])
    assert accepted["status"] == "active"
    assert accepted["decision"]["rule_version"] == "5"


def test_active_factor_correlation_endpoint_uses_current_test_evidence(tmp_path):
    store = Workspace(tmp_path)
    lib = FactorLibrary(store)
    first = candidate(store, .04, 1)
    second = candidate(store, .04, 1)
    other_pool = candidate(store, .04, 1)
    missing = candidate(store, .04, 1)
    superseded = candidate(store, .04, 1)
    for row, pool, status in (
        (first, "test-live", "active"), (second, "test-live", "active"),
        (missing, "test-live", "active"), (other_pool, "test-other", "active"),
        (superseded, "test-live", "superseded"),
    ):
        store.put("factor", {**row, "status": status, "admission_mode": "test", "freeze_id": row["id"]})
        target = store.path(f"{row['values_path']}.test")
        if row is not missing:
            values = lib._values(row)
            if row is second:
                values.iloc[:] = [1, 3, 5, 2, 4]
            values.to_parquet(target)
        store.put("holdout_report", {"id": row["id"], "factor_id": row["id"],
                                    "report": {**row["report"], "purpose": "admission_test"},
                                    "evidence": {"pool": pool, "values_path": str(target.relative_to(store.root))}})

    with TestClient(create_app(tmp_path, enable_coordinator=False), base_url="http://127.0.0.1") as client:
        result = client.get(f"/api/factors/{first['id']}/correlations")
        assert result.status_code == 200
        data = result.json()
        assert data["purpose"] == "admission_test"
        indices = {row["id"]: i for i, row in enumerate(data["factors"])}
        assert set(indices) == {first["id"], second["id"], missing["id"]}
        i, j, k = (indices[row["id"]] for row in (first, second, missing))
        matrix = data["matrix"]
        assert matrix[i][i] == pytest.approx(1)
        assert matrix[i][j] == matrix[j][i] == pytest.approx(.5)
        assert matrix[k] == [None, None, None]
        url = "/api/similarity/factors"
        index = client.get(url).json()
        keys = [item["id"] for item in index["items"]]
        assert set(keys) == set(indices) | {other_pool["id"]}
        query = dict(snapshot=index["snapshot"])
        tile = client.get(url, params=query).json()["matrix"]
        line = client.get(url, params={**query, "anchor": first["id"]}).json()["matrix"][0]
        assert line == tile[keys.index(first["id"])]
        assert line[keys.index(second["id"])] == pytest.approx(.5)
        assert line[keys.index(missing["id"])] is line[keys.index(other_pool["id"])] is None
        store.put("factor", {**second, "status": "superseded"})
        assert client.get(url, params=query).status_code == 409
        assert client.get(f"/api/factors/{superseded['id']}/correlations").status_code == 422


def test_undefined_correlation_and_report_only(tmp_path):
    store = Workspace(tmp_path)
    lib = FactorLibrary(store)
    one = candidate(store, .03, 1)
    lib.admit(one["id"])
    two = candidate(store, .04, 2)
    constant = pd.read_parquet(store.path(two["values_path"])) * 0
    constant.to_parquet(store.path(two["values_path"]))
    assert lib.admit(two["id"])["decision"]["reason"] == "undefined_correlation"
    three = candidate(store, .03, 3)
    three["report"]["purpose"] = "report_only"
    store.put("factor", three)
    with pytest.raises(ValueError):
        lib.admit(three["id"])


def test_serialized_concurrent_admission(tmp_path):
    store = Workspace(tmp_path)
    lib = FactorLibrary(store)
    ids = [candidate(store, ic, fit)["id"] for ic, fit in [(.03, 1), (.04, 2)]]
    with ThreadPoolExecutor(2) as pool:
        list(pool.map(lib.admit, ids))
    active = [f for f in store.list("factor") if f["status"] == "active"]
    assert len(active) == 1 and active[0]["report"]["ic"] == .04
    assert len(store.list("admission")) == 2


def test_frozen_admission_uses_test_metrics_and_backfilled_pool(tmp_path):
    store = Workspace(tmp_path)
    library = FactorLibrary(store)

    def evidence(row, ic, fitness, *, backfill=False, **metrics):
        frozen = {"id": row["id"], "task": {"input_start": "2023-12-01"}}
        row = store.put("factor", {**row, "freeze_id": frozen["id"],
                                  **({} if backfill else {"admission_mode": "test"})})
        proof = {**row["report"], "purpose": "admission_test", "label_version": 2, "ic": ic,
                 "strategy": {**row["report"]["strategy"], "fitness": fitness, **metrics}}
        saved = library.record_test_evidence(row, frozen, library._values(row), proof, {})
        store.put("admission_backfill" if backfill else "holdout_report",
                  {"id": frozen["id"], "factor_id": row["id"], "report": proof, "evidence": saved})
        return row["id"]

    historical = library.admit(candidate(store, .10, 1)["id"])
    old_id = evidence(historical, .03, 1, backfill=True)
    failed = evidence(candidate(store, .99, 9), .5, 3, sharpe=.75)
    assert library.admit(failed)["decision"]["reason"] == "performance_thresholds"
    tied = evidence(candidate(store, .99, 9), .015, 3)
    assert library.admit(tied)["decision"]["reason"] == "ic_below_threshold"
    winner = evidence(candidate(store, .001, 1), .025, 3)
    with ThreadPoolExecutor(2) as pool:
        outcomes = list(pool.map(library.admit, [winner, winner]))
    assert outcomes[0] == outcomes[1] and outcomes[0]["replaces"] == [old_id]
    assert len([item for item in store.list("admission") if item["factor_id"] == winner]) == 1
    assert store.get("factor", old_id)["report"] == historical["report"]


def test_all_conflicts_and_atomic_rollback(tmp_path, monkeypatch):
    store = Workspace(tmp_path)
    lib = FactorLibrary(store)
    def create(ic, fit, pattern):
        row = candidate(store, ic, fit)
        frame = pd.read_parquet(store.path(row["values_path"]))
        frame.loc[:, :] = pattern
        frame.to_parquet(store.path(row["values_path"]))
        return row["id"]
    a = create(.03, 1, [1,2,3,4,5])
    b = create(.03, 2, [3,1,2,4,5])
    lib.admit(a)
    assert lib.admit(b)["status"] == "active"
    c = create(.03, 1.5, [2,1,3,4,5])
    assert lib.admit(c)["status"] == "rejected"
    assert len([f for f in store.list("factor") if f["status"] == "active"]) == 2
    d = create(.04, 3, [2,1,3,4,5])
    original = store.put
    def fail(kind, body, db=None):
        if kind == "factor" and body.get("id") == a and body.get("status") == "superseded":
            raise OSError("simulated transaction failure")
        return original(kind, body, db)
    monkeypatch.setattr(store, "put", fail)
    with pytest.raises(OSError): lib.admit(d)
    assert store.get("factor", a)["status"] == store.get("factor", b)["status"] == "active"
    monkeypatch.setattr(store, "put", original)
    assert len(lib.admit(d)["replaces"]) == 2
