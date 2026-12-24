import numpy as np
import pandas as pd

from minermaster.auxiliary import attach_sources, sources_for
from minermaster.financial_evidence import strict_fields
from minermaster.financial_imputation import BASE, asof_panel, impute, prepare_events
from minermaster.resources import Budget, Meter
from minermaster.store import Workspace


def test_imputation_uses_only_earlier_donors_and_preserves_observations():
    rng = np.random.default_rng(7)
    rows = []
    for year in (2021, 2022, 2023, 2024):
        for number in range(160):
            ratios = dict(zip(BASE, rng.normal(size=len(BASE))))
            ratios["roe"] = 2 * ratios["roa"] + ratios["netprofit_margin"] + 1
            rows.append({"symbol": f"{number:06d}.SZ", "available_at": f"{year}-05-01",
                         "period_end": f"{year}-03-31", "comp_type": 1, "conflicts": (), **ratios})
    frame = pd.DataFrame(rows)
    frame["period_end"] = pd.to_datetime(frame.period_end)
    frame["available_at"] = pd.to_datetime(frame.available_at, utc=True)
    missing = 320
    frame.loc[missing:missing + 2, "roe"] = np.nan
    frame.loc[missing + 1, "comp_type"] = 2
    frame.at[missing + 2, "conflicts"] = ("roe",)
    meter = Meter(Budget(memory_mb=2048))
    panel, details, models, _ = impute(frame, meter)
    observed = frame.roe.notna()
    assert panel.roe[observed].equals(frame.roe[observed])
    assert panel.roe.iloc[missing:missing + 3].notna().tolist() == [True, False, False]
    audit = details[details.feature.eq("roe")].set_index("symbol")
    assert audit.loc["000000.SZ", "status"] == "conditional_mean_lag"
    assert audit.loc["000001.SZ", "status"] == "outside_comparable_scope"
    assert audit.loc["000002.SZ", "status"] == "conflicting_vintage"
    model = next(m for m in models if m["model_id"] == audit.loc["000000.SZ", "model_id"])
    assert model["train_last"] < "2023-05-01"
    modified = frame.copy()
    modified.loc[321:, "roe"] = 20_000
    rescored, *_ = impute(modified, meter)
    assert rescored.roe.iloc[missing] == panel.roe.iloc[missing]


def test_derived_panel_uses_known_company_type_and_matches_asof(tmp_path):
    facts = pd.DataFrame({
        "symbol": ["000001.SZ"] * 3,
        "period_end": pd.to_datetime(["2023-12-31", "2024-03-31", "2023-09-30"]),
        "available_at": pd.to_datetime(["2024-03-21", "2024-04-29", "2024-05-05"], utc=True),
        "roe": [12., np.nan, 99.],
    })
    balances = facts[["symbol", "period_end", "available_at"]].assign(comp_type=1)
    balances.loc[1, "available_at"] += pd.Timedelta(days=1)
    assert pd.isna(prepare_events(facts, balances).comp_type.iloc[1])
    result = asof_panel(facts)
    assert len(result) == 2
    store = Workspace(tmp_path / "w")
    record = store.import_frame(result, {"data_type": "financials", "asset_class": "equity", "market": "cn",
        "source": "test", "frequency": "1d", "timezone": "UTC", "dataset_slug": "imputed",
        "financial_imputation": {"method": "conditional-mean-v1"}}, {"symbol": "symbol", "timestamp": "timestamp"})
    dates = pd.to_datetime(["2024-03-20", "2024-03-21", "2024-04-30", "2024-05-06"], utc=True)
    raw = pd.DataFrame({"symbol": "000001.XSHE", "timestamp": dates})
    source = {"dataset_id": record["id"], "version": record["version"], "time_match": "asof",
              "fields": {"roe": "roe_derived"}}
    configs = sources_for(store, {"auxiliary_sources": [source]}, {"id": "market", "data_type": "bars", "fields": []})
    plan = {"effective_range": {"first": str(dates[0])}, "symbols": ["000001.XSHE"], "estimated_bytes": 0}
    summary = attach_sources(store, raw, configs, Meter(Budget(memory_mb=2048)), plan, True)
    assert raw.roe_derived.fillna(-1).tolist() == [-1., 12., -1., -1.]
    assert strict_fields({"auxiliary_sources": summary}) == {"roe_derived"}
