"""Explicitly labelled synthetic fixture, never a market data substitute."""
from dataclasses import asdict
import numpy as np
import pandas as pd
from .evaluation import EvaluationConfig


def create_demo(store, asset_class="equity", frequency="1d", periods=100):
    rng = np.random.default_rng(42)
    dates = pd.date_range("2024-01-01", periods=periods, freq=frequency, tz="UTC")
    rows = []
    for i in range(10):
        prices = 100*np.cumprod(1+rng.normal(.0005*(i-4), .01, len(dates)))
        for stamp, price in zip(dates, prices):
            rows.append({"timestamp": stamp, "symbol": f"SYN{i:02}", "close": price, "open": price*.999,
                         "high": price*1.01, "low": price*.99, "volume": float(rng.integers(1000,10000))})
    meta = dict(asset_class=asset_class, market="SYNTHETIC", data_type="bars", frequency=frequency,
                source="synthetic-demo", timezone="UTC", name="合成样例 · 非真实行情", timestamp_semantics="bar_close")
    if asset_class in ("futures", "crypto_derivative"):
        meta["contract"] = {"multiplier": 1, "settlement_currency": "USD", "perpetual": True}
    dataset = store.import_frame(pd.DataFrame(rows), meta, {"timestamp": "timestamp", "symbol": "symbol"})
    config = EvaluationConfig(train_end=str(dates[int(periods*.4)]), test_start=str(dates[int(periods*.5)]), test_end=str(dates[-1]), timezone="UTC")
    return {"dataset": dataset, "evaluation": asdict(config)}
