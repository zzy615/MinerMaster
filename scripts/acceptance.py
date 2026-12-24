"""Cross-asset/frequency acceptance and resource measurements on labelled fixtures."""
from dataclasses import asdict
import json
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import numpy as np
import pandas as pd
import psutil
from minermaster.demo import create_demo
from minermaster.evaluation import EvaluationConfig
from minermaster.events import derive_bars, derive_book_features, trades_to_bars
from minermaster.store import Workspace
from minermaster.tasks import run_job


def main():
    store = Workspace("workspace")
    cases = []
    def run_case(name, dataset, config, fields):
        task = store.put("task", {"dataset_id": dataset["id"], "dataset_version": dataset["version"], "engine": "random",
                                  "fields": fields, "evaluation": asdict(config), "max_candidates": 1, "time_budget": 180,
                                  "memory_mb": 2048, "status": "queued", "seed": 0})
        run_job(str(store.root), task["id"])
        result = store.get("task", task["id"])
        cases.append({"name": name, "dataset_id": dataset["id"], "task_id": task["id"], "status": result["status"],
                      "candidates": len(result.get("result_ids", [])), "error": result.get("error"), "asset_class": dataset["asset_class"],
                      "frequency": dataset["frequency"], "mode": config.mode})
        print(json.dumps(cases[-1], ensure_ascii=True), flush=True)
    for asset in ("equity", "crypto_spot", "futures", "crypto_derivative"):
        for mode in (["cross_sectional", "time_series"] if asset in ("equity", "crypto_spot") else ["cross_sectional"]):
            sample = create_demo(store, asset)
            cfg = EvaluationConfig(**{**sample["evaluation"], "mode": mode, "cost_mode": "net", "commission_bps": 1,
                                      "funding_daily": .0001 if asset == "crypto_derivative" else 0})
            run_case(f"{asset}/{mode}", sample["dataset"], cfg, ["close", "volume"])
    for freq in ("1h", "1min"):
        sample = create_demo(store, frequency=freq)
        run_case(f"bars/{freq}", sample["dataset"], EvaluationConfig(**sample["evaluation"]), ["close", "volume"])
    dates = pd.date_range("2024-01-01", periods=85, freq="1min", tz="UTC")
    rows, books = [], []
    rng = np.random.default_rng(8)
    for asset in range(5):
        for seq, stamp in enumerate(dates):
            price = 100+asset*5+seq*.1+float(rng.normal(0,.2))
            rows.append({"timestamp": stamp, "symbol": f"EV{asset}", "price": price, "quantity": 10+asset})
            books.append({"timestamp": stamp, "symbol": f"EV{asset}", "kind": "snapshot", "sequence": seq,
                          "bids": [[price-.1,10.]], "asks": [[price+.1,12.]]})
    base = dict(asset_class="crypto_spot", market="SYNTHETIC", source="synthetic-events", timezone="UTC", frequency="tick")
    for kind, frame, transform in [("trades", pd.DataFrame(rows), derive_bars), ("orderbook", pd.DataFrame(books), derive_book_features)]:
        original = store.import_frame(frame, {**base, "data_type": kind}, {"timestamp": "timestamp", "symbol": "symbol"})
        converted = transform(store, original["id"], "1min")
        data = store.read(converted["id"])
        times = sorted(data.timestamp.unique())
        cfg = EvaluationConfig(train_end=str(times[35]), test_start=str(times[45]), test_end=str(times[-1]), timezone="UTC")
        run_case(f"{kind}/derived-bars", converted, cfg, ["close"])
    resources = []
    for size in (1000,10000,100000):
        frame = pd.DataFrame({"timestamp": pd.date_range("2024-01-01", periods=size, freq="s", tz="UTC"),
                              "symbol": "SYN", "price": np.arange(size)*.001+100, "quantity": 1.})
        started = time.perf_counter()
        output = trades_to_bars(frame)
        resources.append({"events": size, "seconds": time.perf_counter()-started, "rss_bytes": psutil.Process().memory_info().rss,
                          "input_bytes": int(frame.memory_usage(deep=True).sum()), "output_bars": len(output)})
    report = {"fixture": "synthetic, not market performance", "cases": cases, "resources": resources,
              "limits": "sample measurements only; task memory/time budgets are enforced separately"}
    Path("reports").mkdir(exist_ok=True)
    Path("reports/acceptance.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    if any(case["status"] != "completed" or case["candidates"] < 1 for case in cases):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
