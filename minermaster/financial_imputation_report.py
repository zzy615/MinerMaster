"""Publish a separately versioned PIT financial-ratio panel and cell audit."""
import json

import numpy as np
import pandas as pd

from .financial_imputation import BASE, METHOD, PREDICTORS, asof_panel, impute, load_events, prepare_events


def write_coverage(panel, audit, out):
    years = panel.available_at.dt.tz_convert("Asia/Shanghai").dt.year
    periods = panel.period_end.dt.year
    keys = panel[["symbol"]].assign(year=years, report_year=periods)
    missing = audit.assign(filled=audit.estimate.notna(), report_year=audit.period_end.dt.year)
    for name, axes in {
        "by_year": ["year"], "by_report_year": ["report_year"], "by_stock": ["symbol"],
        "by_indicator": ["feature"], "by_year_indicator": ["year", "feature"],
        "by_stock_indicator": ["symbol", "feature"], "by_year_stock_indicator": ["year", "symbol", "feature"],
    }.items():
        base_axes = [axis for axis in axes if axis != "feature"]
        if "feature" in axes:
            total = keys.assign(join_key=1).merge(pd.DataFrame({"feature": list(PREDICTORS), "join_key": 1}))
            totals = total.groupby(axes).size()
        elif base_axes:
            totals = keys.groupby(base_axes).size() * len(PREDICTORS)
        counts = missing.groupby(axes).agg(missing=("status", "size"), filled=("filled", "sum"),
                                            published_fills=("published_fill", "sum"))
        result = totals.rename("cells").to_frame().join(counts).fillna(0).astype("int64")
        result["remaining"] = result.missing - result.filled
        result["fill_rate"] = result.filled / result.missing.replace(0, np.nan)
        result.reset_index().to_csv(out / f"{name}.csv", index=False, encoding="utf-8-sig")
    missing.groupby(["feature", "status"]).size().rename("cells").reset_index().to_csv(
        out / "missing_reasons.csv", index=False, encoding="utf-8-sig")


def write_validation(checks, out):
    if checks.empty:
        columns = ["year", "feature", "n", "mae", "rmse", "cohort_median_mae", "n_with_real_lag",
                   "model_mae_on_lag_sample", "real_lag_mae"]
        pd.DataFrame(columns=columns).to_csv(out / "masked_validation.csv", index=False, encoding="utf-8-sig")
        return
    checks.to_parquet(out / "masked_predictions.parquet", index=False)
    rows = []
    for (year, indicator), group in checks.groupby(["year", "feature"]):
        error = group.prediction - group.observed
        comparable = group.real_lag.notna()
        rows.append({"year": int(year), "feature": indicator, "n": len(group),
                     "mae": error.abs().mean(), "rmse": np.sqrt(np.square(error).mean()),
                     "cohort_median_mae": (group.cohort_median - group.observed).abs().mean(),
                     "n_with_real_lag": int(comparable.sum()),
                     "model_mae_on_lag_sample": error[comparable].abs().mean(),
                     "real_lag_mae": (group.real_lag - group.observed).abs().mean()})
    pd.DataFrame(rows).to_csv(out / "masked_validation.csv", index=False, encoding="utf-8-sig")


def write_filled_cells(audit, out):
    selected = audit.loc[audit.estimate.notna()].copy()
    selected["available_at_shanghai"] = selected.available_at.dt.tz_convert("Asia/Shanghai")
    selected.to_csv(out / "filled_cells.csv", index=False, encoding="utf-8-sig")


def run(store, indicator, balance, out, meter, publish, *, progress=lambda _: None, job_id=None):
    out.mkdir(parents=True, exist_ok=False)
    sources = [{"id": row["id"], "version": row["version"]} for row in (indicator, balance)]
    progress({"phase": "indicator"})
    indicators, indicator_info = load_events(store, indicator, BASE, meter)
    progress({"phase": "balance", "indicator_events": len(indicators)})
    balances, balance_info = load_events(store, balance, ["comp_type"], meter)
    frame = prepare_events(indicators, balances)
    progress({"phase": "fit", "events": len(frame), "features_total": len(PREDICTORS)})
    completed = []

    def report_feature(row):
        completed.append(row)
        progress({"phase": "fit", "features_done": len(completed), "features_total": len(PREDICTORS),
                  "indicators": completed})

    panel, audit, models, checks = impute(frame, meter, report_feature)
    progress({"phase": "audit"})
    visible = asof_panel(panel)
    keys = pd.MultiIndex.from_frame(visible[["symbol", "period_end", "available_at"]])
    audit["published_fill"] = audit.estimate.notna() & pd.MultiIndex.from_frame(
        audit[["symbol", "period_end", "available_at"]]).isin(keys)
    audit["original_value"] = np.nan
    audit.to_csv(out / "missing_cells.csv.gz", index=False, encoding="utf-8-sig", compression="gzip")
    write_filled_cells(audit, out)
    with (out / "models.jsonl").open("w", encoding="utf-8") as stream:
        for model in models:
            stream.write(json.dumps(model, allow_nan=False) + "\n")
    write_coverage(panel, audit, out)
    write_validation(checks, out)
    info = {"method": METHOD, "sources": sources, "features": list(PREDICTORS), "events": len(panel),
            "published_events": len(visible), "companies": int(panel.symbol.nunique()),
            "missing_cells": len(audit), "filled_cells": int(audit.estimate.notna().sum()),
            "published_fills": int(audit.published_fill.sum()), "masked_predictions": len(checks),
            "indicator_diagnostics": indicator_info, "balance_diagnostics": balance_info}
    summary = out / "summary.json"
    info["resources"] = meter.report()
    summary.write_text(json.dumps(info, ensure_ascii=False, indent=2), encoding="utf-8")
    meter.output(sum(path.stat().st_size for path in out.iterdir() if path.is_file()))
    if publish:
        progress({"phase": "publish", "filled_cells": info["filled_cells"], "published_fills": info["published_fills"]})
        audit_path = out.relative_to(store.root.parent) if out.is_relative_to(store.root.parent) else out
        metadata = {"asset_class": "equity", "market": "cn", "data_type": "financials", "frequency": "1d",
                    "source": "derived", "timezone": "Asia/Shanghai", "timestamp_semantics": "available_at",
                    "dataset_slug": "fina_imputed", "display_name": "A股财务比率（条件均值填补）",
                    "financial_imputation": {"method": METHOD, "audit": str(audit_path),
                                             "features": list(PREDICTORS),
                                             **({"job_id": job_id} if job_id else {})}}
        dataset = store.import_frame(visible, metadata, {"timestamp": "timestamp", "symbol": "symbol"},
                                     parent={"sources": sources, "operation": METHOD}, meter=meter)
        info["dataset"] = {"id": dataset["id"], "version": dataset["version"]}
    info["resources"] = meter.report()
    final_summary = out / "summary.tmp"
    final_summary.write_text(json.dumps(info, ensure_ascii=False, indent=2), encoding="utf-8")
    final_summary.replace(summary)
    return info
