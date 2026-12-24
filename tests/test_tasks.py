from dataclasses import asdict
import time
import numpy as np
import pandas as pd
import pytest
from minermaster.evaluation import EvaluationConfig
from minermaster.store import Workspace
from minermaster.resources import ResourcePool
from minermaster.tasks import Coordinator, run_job, validate_job
from minermaster.formula import Runtime


def dataset_and_job(store, engine="random", **kwargs):
    rng = np.random.default_rng(4)
    dates = pd.date_range("2024-01-01", periods=85, tz="UTC")
    rows = []
    for asset in range(8):
        prices = 100*np.cumprod(1+rng.normal(.001*(asset-3), .01, len(dates)))
        for timestamp, close in zip(dates, prices):
            rows.append({"timestamp": timestamp, "symbol": f"A{asset}", "close": close, "volume": float(rng.integers(100,1000))})
    record = store.import_frame(pd.DataFrame(rows), dict(asset_class="equity", market="test", data_type="bars", frequency="1d", source="synthetic-test", timezone="UTC"),
                                {"timestamp": "timestamp", "symbol": "symbol"})
    config = EvaluationConfig(train_end="2024-02-01", test_start="2024-02-05", test_end="2024-03-20")
    return {"dataset_id": record["id"], "engine": engine, "fields": ["close", "volume"], "evaluation": asdict(config),
            "max_candidates": 2, "time_budget": 120, "memory_mb": 2048, **kwargs}


def test_direct_random_pipeline_and_snapshot(tmp_path):
    store = Workspace(tmp_path)
    job = dataset_and_job(store)
    task = store.put("task", {**job, "status": "queued"})
    run_job(str(tmp_path), task["id"])
    result = store.get("task", task["id"])
    assert result["status"] == "completed", result
    assert len(result["result_ids"]) == 2
    assert store.list("factor") and store.list("node") and store.list("admission")


def test_coordinator_spawn_and_recovery(tmp_path):
    store = Workspace(tmp_path)
    interrupted = store.put("task", {"status": "running"})
    coordinator = Coordinator(store, resource_pool=ResourcePool(limit_mb=512))
    try:
        assert store.get("task", interrupted["id"])["status"] == "interrupted"
        task = coordinator.submit(dataset_and_job(store, memory_mb=512))
        end = time.monotonic() + 40
        while time.monotonic() < end:
            state = store.get("task", task["id"])
            if state["status"] in ("completed", "failed", "interrupted"):
                break
            time.sleep(.2)
        assert state["status"] == "completed", state
    finally:
        coordinator.close()


def test_cancel_queued_task(tmp_path):
    store = Workspace(tmp_path)
    coordinator = Coordinator(store, concurrency=0, resource_pool=ResourcePool(limit_mb=512))
    try:
        task = coordinator.submit(dataset_and_job(store, memory_mb=512))
        assert coordinator.cancel(task["id"])["status"] == "cancelled"
    finally:
        coordinator.close()


@pytest.mark.parametrize("limit,error_type", [({"time_budget": .000001}, "TimeoutError"), ({"memory_mb": 1}, "MemoryError")])
def test_worker_resource_budget(tmp_path, limit, error_type):
    store = Workspace(tmp_path)
    task = store.put("task", {**dataset_and_job(store), **limit, "status": "queued"})
    run_job(str(tmp_path), task["id"])
    result = store.get("task", task["id"])
    assert result["status"] == "failed" and result["error_type"] == error_type


def test_running_cancel_is_persistent(tmp_path):
    store = Workspace(tmp_path)
    coordinator = Coordinator(store, resource_pool=ResourcePool(limit_mb=512))
    try:
        task = coordinator.submit(dataset_and_job(store, max_candidates=1000, memory_mb=512))
        end = time.monotonic()+15
        while time.monotonic() < end and store.get("task", task["id"])["status"] == "queued":
            time.sleep(.1)
        coordinator.cancel(task["id"])
        end = time.monotonic()+8
        while time.monotonic() < end and store.get("task", task["id"])["status"] not in ("cancelled", "completed"):
            time.sleep(.1)
        assert store.get("task", task["id"])["status"] == "cancelled"
        assert store.get("cancellation", task["id"])
    finally:
        coordinator.close()


def test_formula_cache_reused_between_tasks(tmp_path, monkeypatch):
    store = Workspace(tmp_path)
    job = dataset_and_job(store)
    first = store.put("task", {**job, "status": "queued"})
    run_job(str(tmp_path), first["id"])
    assert store.get("task", first["id"])["status"] == "completed"
    assert list((store.root/"cache").glob("*.parquet"))
    def cannot_recompute(*args, **kwargs):
        raise AssertionError("cached formula should not be recomputed")
    monkeypatch.setattr(Runtime, "compute", cannot_recompute)
    second = store.put("task", {**job, "status": "queued"})
    run_job(str(tmp_path), second["id"])
    assert store.get("task", second["id"])["status"] == "completed"


def test_symbol_scope_is_snapshot_and_separate_pool(tmp_path):
    store = Workspace(tmp_path)
    job = dataset_and_job(store, symbols=["A0", "A1", "A2"])
    task = store.put("task", {**job, "status": "queued"})
    run_job(str(tmp_path), task["id"])
    assert store.get("task", task["id"])["status"] == "completed"
    assert all(f["symbols"] == ["A0", "A1", "A2"] for f in store.list("factor"))
