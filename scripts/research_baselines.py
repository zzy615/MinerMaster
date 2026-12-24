"""Reproduce fixed, local A-share baselines without a mining or admission job."""
from dataclasses import asdict, replace
import argparse
from pathlib import Path

import numpy as np

from minermaster.evaluation import EvaluationConfig, backtest, evaluate, utc
from minermaster.formula import panels
from minermaster.ingestion import materialize
from minermaster.resources import Budget, Meter
from minermaster.store import Workspace, encode


FORMATION = "2022-06-01"
RANGES = {
    "training": ("2022-06-02", "2023-12-29"),
    "validation": ("2024-01-02", "2024-12-31"),
    "retest": ("2025-01-02", "2026-10-19"),
}
LOOKBACK_START = "2022-02-01"
FIELDS = ["close", "openPrice", "turnoverValue", "turnoverRate", "isOpen"]
STRATEGY_METRICS = ("sharpe", "returns", "max_dd", "calmar", "turnover", "winning_rate", "fitness", "completed_trades")


def report(store, record, size):
    meter = Meter(Budget(memory_mb=2048, scan_bytes=2 * 1024**3, seconds=300))
    formation = materialize(store, record, meter, columns=["symbol", "turnoverValue", "isOpen"],
                            start=FORMATION, end=utc(FORMATION + " 23:59:59").isoformat())
    active = formation.loc[(formation.isOpen == 1) & (formation.turnoverValue > 0)]
    symbols = (active.sort_values(["turnoverValue", "symbol"], ascending=[False, True]).symbol
               .drop_duplicates().head(size).tolist())
    if len(symbols) < 10:
        raise ValueError("形成日可交易样本不足")
    scope_end = (utc(RANGES["retest"][1]) + np.timedelta64(1, "D")).isoformat()
    batch = materialize(store, record, meter, columns=["timestamp", "symbol", *FIELDS],
                        start=LOOKBACK_START, end=scope_end, symbols=symbols)
    meter.rows = len(batch)
    data = panels(batch, FIELDS)
    del batch
    open_mask = data["isOpen"].eq(1)
    prices = data["close"].where(open_mask & data["close"].gt(0))
    opens = data["openPrice"].where(open_mask & data["openPrice"].gt(0))
    daily = prices.pct_change(fill_method=None)
    turnover = data["turnoverRate"].where(open_mask & data["turnoverRate"].ge(0))
    amount = data["turnoverValue"].where(open_mask & data["turnoverValue"].gt(0))
    signals = {
        "5日反转": -(prices / prices.shift(5) - 1),
        "异常换手": -(turnover.rolling(5).mean() / turnover.shift(5).rolling(60).median().where(lambda x: x > 0)),
        "隔夜5日反转": -(np.log(opens / prices.shift(1)).rolling(5).sum()),
        "日内5日反转": -(np.log(prices / opens).rolling(5).sum()),
        "20日流动性": -(daily.abs() / amount).rolling(20).mean(),
        "20日下行波动": -(daily.clip(upper=0).pow(2).rolling(20).mean().pow(.5)),
        "60日趋势跳过近5日": prices.shift(5) / prices.shift(60) - 1,
    }
    output = {"dataset": record["id"], "dataset_version": record["version"], "symbols": symbols,
              "formation": FORMATION, "ranges": RANGES,
              "universe": "形成日正常交易、成交额为正，按成交额取前 N；后续无换样，停牌或缺价保留。",
              "limitations": "历史复测；使用供应商复权收盘价并按 isOpen 过滤。未模拟涨跌停、借券可得性及指数调仓。",
              "trials": [], "equal_weight": {}, "attempts": len(signals) * 3}
    for stage, (first, last) in RANGES.items():
        start = utc(first)
        # Use the final available bar of the declared last calendar day.
        end = utc(last) + np.timedelta64(1, "D") - np.timedelta64(1, "ns")
        for h in (5, 10, 20):
            config = EvaluationConfig(horizon=h, holding_period=h, rebalance_interval=h,
                train_end="2022-05-31", test_start=start.isoformat(), test_end=end.isoformat(),
                execution_delay=1, cost_mode="net", commission_bps=5, slippage_bps=2,
                position_mode="long_only", currency="CNY", timezone="Asia/Shanghai")
            daily_context = (prices.index >= start) & (prices.index <= end)
            equal = prices.notna().astype(float)
            for cost in ("gross", "net"):
                ref_cfg = replace(config, cost_mode=cost)
                _, benchmark = backtest(equal, prices, ref_cfg, aligned=True, group=1, with_metrics=True, meter=meter)
                output["equal_weight"][f"{stage}:{h}:{cost}"] = benchmark
            for name, signal in signals.items():
                signal = signal.replace([np.inf, -np.inf], np.nan).where(open_mask)
                signal.attrs["preserve_missing"] = True
                result = {"hypothesis": name, "phase": stage, "horizon": h,
                          "coverage": float(signal.loc[daily_context].notna().to_numpy().mean()), "portfolios": {}}
                # The sign and periods were fixed before evaluating all three stages.
                for cost in ("gross", "net"):
                    for mode in ("long_only", "long_short"):
                        cfg = replace(config, position_mode=mode, cost_mode=cost)
                        evaluation = evaluate(signal, prices, cfg, aligned=True, meter=meter)
                        result["portfolios"][f"{mode}:{cost}"] = {
                            key: evaluation["strategy"][key] for key in STRATEGY_METRICS}
                        if mode == "long_only" and cost == "net":
                            cumulative = 0.0
                            cumulative_ic = []
                            for point in evaluation["ic_series"]:
                                if point["value"] is None:
                                    cumulative_ic.append({**point})
                                else:
                                    cumulative += point["value"]
                                    cumulative_ic.append({**point, "value": cumulative})
                            result.update(pearson_ic=evaluation["ic"], rank_ic=evaluation["rank_ic"],
                                group_returns=evaluation["group_summary"], ic_series=evaluation["ic_series"],
                                cumulative_ic=cumulative_ic)
                output["trials"].append(result)
    output["evaluation_template"] = asdict(config)
    output["resources"] = meter.report()
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", default="workspace")
    parser.add_argument("--dataset", required=True)
    parser.add_argument("--symbols", type=int, default=60)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    store = Workspace(args.workspace)
    result = report(store, store.get("dataset", args.dataset), args.symbols)
    args.output.write_text(encode(result), encoding="utf-8")
    print(f"{len(result['trials'])} rows, {len(result['symbols'])} symbols, {args.output}")


if __name__ == "__main__":
    main()
