"""Measure an identical, bounded A-share sample across workspace formats."""
from dataclasses import asdict
import json
from pathlib import Path
from tempfile import TemporaryDirectory

import pandas as pd

from minermaster.evaluation import EvaluationConfig, utc
from minermaster.ingestion import publish
from minermaster.research_input import prepare
from minermaster.research_run import independent_report
from minermaster.resources import Budget, Meter
from minermaster.store import Workspace
from minermaster.tasks import run_job


def main():
    root = Path(__file__).resolve().parents[1]
    reports = root / "reports"
    source = Path("F:/daily_data/06_stock_daily/02_raw_prices_derived/2025")
    inputs = sorted(source.glob("2025-01-*.csv"))
    if len(inputs) < 16:
        raise ValueError("需要至少 16 个 2025 年 1 月的 A 股日线文件")
    symbols = ["000001.XSHE", "000002.XSHE", "000006.XSHE", "000007.XSHE"]
    dates = [path.stem + "T00:00:00+08:00" for path in inputs]
    config = asdict(EvaluationConfig(horizon=1, train_end=dates[6], validation_start=dates[7],
                                    validation_end=dates[12], test_start=dates[13], test_end=dates[-1],
                                    rebalance_interval=1))
    summary = {"sample": "A-share daily January 2025", "files": len(inputs), "symbols": symbols,
               "cold_definition": "empty application input cache; OS file cache may be warm",
               "training_start": dates[1], "training_end": dates[6], "formats": {}}
    budget = Budget(memory_mb=512, seconds=120)
    with TemporaryDirectory(dir=reports, prefix=".aligned-") as workdir:
        store = Workspace(workdir)
        reference = None
        for mode, fmt in [("external", "csv"), ("managed", "feather"), ("managed", "parquet")]:
            record = publish(store, inputs, dict(asset_class="equity", market="cn", data_type="bars", frequency="1d",
                             source="daily_data", dataset_slug="aligned", timezone="Asia/Shanghai"),
                             {"tradeDate": "timestamp", "secID": "symbol", "closePrice_raw_derived": "close"},
                             mode=mode, output="parquet" if fmt == "csv" else fmt,
                             fields=["close"], symbols=symbols, budget=budget)
            task = {"dataset_id": record["id"], "dataset_version": record["version"], "fields": ["close"], "symbols": symbols,
                    "input_start": dates[1], "research": {"horizons": [1], "fixed_horizon": 1},
                    "evaluation": config, "warmup_bars": 1, "engine": "random", "max_candidates": 1,
                    "memory_mb": budget.memory_mb, "time_budget": budget.seconds, "status": "queued", "seed": 1}
            plan, cold_frame = prepare(store, task, meter=Meter(budget))
            warm, frame = prepare(store, task, meter=Meter(budget))
            ordered = lambda data: data.sort_values(["timestamp", "symbol"]).reset_index(drop=True)
            pd.testing.assert_frame_equal(ordered(cold_frame), ordered(frame), check_dtype=False)
            if reference is None:
                reference = ordered(frame)
            pd.testing.assert_frame_equal(reference, ordered(frame), check_dtype=False)
            summary["formats"][fmt] = {
                "cold": plan["read_metrics"], "warm": warm["read_metrics"], "warm_cache_hit": warm["input_cache_hit"],
                "workspace_disk_bytes": sum(p.stat().st_size for p in store.path(record["path"]).rglob("*") if p.is_file()),
                "source_disk_bytes": sum(item["size"] for item in record["source_files"]) if fmt == "csv" else None,
            }
        submitted = store.put("task", task)
        try:
            prepare(store, task, phase="test")
        except ValueError as error:
            if "冻结" not in str(error):
                raise
            summary["unfrozen_test_blocked"] = True
        else:
            raise AssertionError("测试阶段接受了未冻结任务")
        run_job(str(store.root), submitted["id"])
        task = store.get("task", submitted["id"])
        if task["status"] != "completed" or not task["result_ids"]:
            raise RuntimeError(str(task.get("error") or "验证样本没有生成可回放候选"))
        decisions = store.list("admission")
        report = independent_report(store, task["result_ids"][0], Meter(budget))
        assert store.list("admission") == decisions
        assert utc(task["input_plan"]["effective_range"]["last"]) <= utc(config["train_end"])
        assert utc(task["validation_plan"]["effective_range"]["last"]) <= utc(config["validation_end"])
        summary["leakage_probes"] = {"training_cutoff": True, "validation_cutoff": True, "unchanged_admission": True}
        summary["workflow"] = {"phase": task["phase"], "peak_rss": task["peak_rss"], "seconds": task["elapsed_seconds"],
                               "validation_end": task["validation_plan"]["end"], "testing_end": report["input_plan"]["end"],
                               "independence": report["independence"], "training_rows": task["input_plan"]["rows"]}
    result = reports / "aligned-research-local.json"
    result.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(result, flush=True)


if __name__ == "__main__":
    main()
