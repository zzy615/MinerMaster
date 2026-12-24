"""Publish a separately versioned PIT financial-ratio panel and cell audit."""
import argparse
import json
from pathlib import Path

from minermaster.financial_imputation_report import run
from minermaster.resources import Budget, Meter
from minermaster.store import Workspace


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", type=Path, default=Path("workspace"))
    parser.add_argument("--indicator", required=True)
    parser.add_argument("--balance", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--publish", action="store_true")
    args = parser.parse_args()
    store = Workspace(args.workspace)
    indicator = store.get("dataset", args.indicator)
    balance = store.get("dataset", args.balance)
    if indicator.get("financial_profile") != "04_tushare_fina_indicator" or balance.get(
            "financial_profile") != "02_tushare_balancesheet":
        parser.error("--indicator 和 --balance 必须指定对应的 Tushare 数据版本")
    meter = Meter(Budget(memory_mb=2048, seconds=None, scan_bytes=None))
    result = run(store, indicator, balance, args.output.resolve(), meter, args.publish,
                 progress=lambda row: print(json.dumps(row), flush=True))
    print(json.dumps(result, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
