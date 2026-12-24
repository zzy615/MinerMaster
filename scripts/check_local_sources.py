"""Read-only smoke run on bounded samples of the three configured local data roots."""
import json
from pathlib import Path
import sys
import time
from uuid import uuid4

import psutil

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from minermaster.data_jobs import DataJobs, TERMINAL
from minermaster.resources import ResourcePool
from minermaster.store import Workspace


def evaluate_sample(store, name, dataset):
    from minermaster.evaluation import EvaluationConfig, evaluate
    from minermaster.formula import Runtime, panels

    chosen = store.read(dataset["id"], columns=["timestamp", "symbol", "close"])
    price = panels(chosen, ["close"])["close"]
    if len(price) < 12:
        raise ValueError(f"{name}: 样本不足，无法完成公式评估")
    split = len(price) // 2
    cfg = EvaluationConfig(
        mode="time_series", horizon=1, holding_period=1, rebalance_interval=1,
        train_end=price.index[split - 1].isoformat(),
        test_start=price.index[split].isoformat(), test_end=price.index[-1].isoformat(),
    )
    expression = "ts_delta(close,1)"
    result = evaluate(Runtime().compute(expression, {"close": price}), price, cfg)
    return {"formula": expression, "dataset_id": dataset["id"], "observations": len(price),
            "symbols": list(price.columns), "ic": result["ic"], "purpose": "链路验收"}


def main():
    report = Path(__file__).resolve().parents[1] / "reports"
    store = Workspace(report / ("local-check-" + uuid4().hex[:8]))
    jobs = DataJobs(store, ResourcePool())
    cases = [
        ("L1", {
            "paths": ["F:/L1_data/asof_20250102.parquet"],
            "metadata": dict(asset_class="equity", market="cn", data_type="orderbook", frequency="1min",
                             source="local_l1", dataset_slug="l1_snapshot", timezone="Asia/Shanghai",
                             adapter="l1", book_kind="snapshot", partition_semantics="trading_date"),
            "mapping": {"instrument_id": "symbol"},
            "fields": ["last_px", "mid_px", "stale", "delta_volume", "bid_px_1", "ask_px_1", "bid_sz_1", "ask_sz_1"],
            "start": "2025-01-02T01:31:00Z", "end": "2025-01-02T02:00:00Z",
            "symbols": ["000001.XSHE"],
        }),
        ("daily", {
            "paths": [str(path) for path in sorted(Path(
                "F:/daily_data/06_stock_daily/02_raw_prices_derived/2025").glob("2025-01-*.csv"))],
            "metadata": dict(asset_class="equity", market="cn", data_type="bars", frequency="1d",
                             source="daily_data", dataset_slug="raw_daily", timezone="Asia/Shanghai"),
            "mapping": dict(tradeDate="timestamp", secID="symbol", closePrice_raw_derived="close"),
            "fields": ["close"], "symbols": ["000001.XSHE", "000002.XSHE", "000006.XSHE", "000007.XSHE"],
            "mode": "managed", "output": "feather",
        }),
        ("Tardis", {
            "paths": ["F:/tardis_crypto/tardis_crypto/trades/binance-futures_trades_2024-01-01_XRPUSDT.csv.gz"],
            "metadata": dict(asset_class="crypto_derivative", market="binance", data_type="trades",
                             frequency="event", source="tardis", dataset_slug="xrp_trades",
                             timezone="UTC", time_unit="us", partition_semantics="utc_date"),
            "mapping": {"amount": "quantity"},
            "fields": ["price", "quantity", "local_timestamp"],
            "start": "2024-01-01T00:00:00Z", "end": "2024-01-01T00:01:00Z",
            "mode": "managed", "output": "parquet",
        }),
    ]
    results = []
    scaling = []
    guards = []
    try:
        for name, params in cases:
            queued = jobs.submit("publish", params, {"seconds": 120})
            deadline = time.monotonic() + 125
            while time.monotonic() < deadline:
                result = store.get("data_job", queued["id"])
                if result["status"] in TERMINAL:
                    break
                time.sleep(.2)
            if result["status"] not in TERMINAL:
                jobs.cancel(queued["id"])
                raise TimeoutError(name)
            result = {**result, "case": name}
            if result["status"] == "completed":
                ident = result["result"]["dataset_id"]
                frame = store.read(ident)
                result["roundtrip_rows"] = len(frame)
                assert not frame.empty
            results.append(result)
            print(name, result["status"], result.get("error") or result["progress"], flush=True)
            if result["status"] == "completed":
                dataset = store.get("dataset", ident)
                if name != "daily":
                    derived = jobs.submit("derive", dict(dataset_id=ident, start=params["start"], end=params["end"],
                                                         frequency="1s" if name == "Tardis" else "1min"))
                    dataset = jobs.wait(derived["id"], seconds=45)
                result["evaluation"] = evaluate_sample(store, name, dataset)
                print(name, "evaluated", result["evaluation"]["observations"], flush=True)
        daily_params = next(params for name, params in cases if name == "daily")
        for days in (1, 4, len(daily_params["paths"])):
            run = jobs.submit("publish", {**daily_params, "paths": daily_params["paths"][:days]})
            jobs.wait(run["id"], seconds=45)
            # The coordinator writes the sampled peak once the process exits.
            for _ in range(30):
                metrics = store.get("data_job", run["id"])
                if "sampled_peak_rss" in metrics:
                    break
                time.sleep(.1)
            scaling.append({"days": days, **metrics["progress"], "sampled_peak_rss": metrics.get("sampled_peak_rss"),
                            "budget": metrics["budget"]})
        try:
            jobs.submit("preview", {"path": daily_params["paths"][0]}, {"memory_mb": jobs.pool.limit_mb + 1})
        except ValueError as exc:
            guards.append({"case": "preflight_reject", "error": str(exc)})
        run = jobs.submit("publish", {**daily_params, "paths": daily_params["paths"][:1]}, {"scan_bytes": 64})
        try:
            jobs.wait(run["id"])
        except ValueError:
            state = store.get("data_job", run["id"])
            if state["status"] != "failed" or store.find("dataset", run["id"]):
                raise RuntimeError("超限作业状态异常")
            guards.append({"case": "run_limit", "status": state["status"], "error": state["error"]})
        tardis = next(params for name, params in cases if name == "Tardis")
        run = jobs.submit("publish", tardis)
        end = time.monotonic() + 10
        while time.monotonic() < end and store.get("data_job", run["id"])["status"] == "queued":
            time.sleep(.05)
        jobs.cancel(run["id"])
        try:
            jobs.wait(run["id"])
        except ValueError:
            state = store.get("data_job", run["id"])
            if state["status"] != "cancelled" or store.find("dataset", run["id"]):
                raise RuntimeError("取消作业状态异常")
            guards.append({"case": "cancel", "status": state["status"], "error": state["error"]})
        if len(guards) != 3:
            raise RuntimeError("资源保护验收记录不完整")
    finally:
        jobs.close()
        (report / "local-source-smoke.json").write_text(
            json.dumps({"workspace": str(store.root), "cases": results, "scaling": scaling, "guards": guards,
                        "machine": {"logical_cpu": psutil.cpu_count(), "ram_bytes": psutil.virtual_memory().total,
                                    "shared_memory_mb": jobs.pool.limit_mb}}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    return int(any(result["status"] != "completed" for result in results))


if __name__ == "__main__":
    raise SystemExit(main())
