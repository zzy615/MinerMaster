"""Run the four real engines on one small, previously verified local data version."""
import json
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from minermaster.evaluation import EvaluationConfig
from minermaster.resources import ResourcePool
from minermaster.store import Workspace
from minermaster.tasks import Coordinator, ENGINES
from dataclasses import asdict


def main():
    report = Path(__file__).resolve().parents[1] / "reports"
    source = json.loads((report / "local-source-smoke.json").read_text(encoding="utf-8"))
    store = Workspace(source["workspace"])
    daily = next(result for result in source["cases"] if result["case"] == "daily")
    dataset_id = daily["result"]["dataset_id"]
    prices = store.read(dataset_id, ["timestamp", "symbol"])
    days = sorted(prices.timestamp.unique())
    symbols = sorted(prices.symbol.unique())
    mid = len(days) // 2
    config = EvaluationConfig(mode="cross_sectional", horizon=1, holding_period=1, rebalance_interval=1,
                              train_end=days[mid - 1].isoformat(), test_start=days[mid].isoformat(),
                              test_end=days[-1].isoformat(), groups=3)
    pool = ResourcePool()
    coordinator = Coordinator(store, resource_pool=pool)
    results = {}
    try:
        for engine in sys.argv[1:] or ENGINES:
            queued = coordinator.submit(dict(dataset_id=dataset_id, engine=engine, fields=["close"], symbols=symbols,
                                             input_start=days[0].isoformat(), evaluation=asdict(config),
                                             memory_mb=min(1024, pool.limit_mb), time_budget=120, max_candidates=2,
                                             max_calls=2, rounds=1, epochs=4,
                                             idea="Explore close-only directional and rolling price formulas."))
            deadline = time.monotonic() + 125
            result = queued
            while time.monotonic() < deadline:
                result = store.get("task", queued["id"])
                if result["status"] in {"completed", "failed", "cancelled", "interrupted"}:
                    break
                time.sleep(.25)
            results[engine] = {key: result.get(key) for key in ("id", "status", "error", "dataset_version", "input_plan",
                                                                "result_ids", "llm_calls", "llm_tokens")}
            print(engine, result["status"], len(result.get("result_ids", [])), result.get("error"), flush=True)
    finally:
        coordinator.close()
        (report / "local-engines-smoke.json").write_text(
            json.dumps({"workspace": str(store.root), "cases": results}, ensure_ascii=False, indent=2), encoding="utf-8")
    return int(any(result["status"] != "completed" or not result["result_ids"] for result in results.values()))


if __name__ == "__main__":
    raise SystemExit(main())
