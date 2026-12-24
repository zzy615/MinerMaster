"""Disclosure-time conditional means for comparable mainland financial ratios."""
from collections import Counter

import numpy as np
import pandas as pd

from .financial_evidence import canonical_symbol
from .vendor_financial import vendor_original_events


METHOD = "conditional-mean-v1"
PREDICTORS = {
    "roe": ("roa", "netprofit_margin", "assets_to_eqt"),
    "roa": ("roe", "netprofit_margin", "assets_turn"),
    "roic": ("roa", "op_of_gr", "debt_to_assets"),
    "grossprofit_margin": ("netprofit_margin", "op_of_gr", "assets_turn"),
    "netprofit_margin": ("grossprofit_margin", "op_of_gr", "assets_turn"),
    "debt_to_assets": ("currentdebt_to_debt", "int_to_talcap", "assets_turn"),
    "current_ratio": ("quick_ratio", "cash_ratio", "debt_to_assets"),
    "quick_ratio": ("current_ratio", "cash_ratio", "debt_to_assets"),
    "assets_turn": ("fa_turn", "ca_turn", "grossprofit_margin"),
}
BASE = sorted(set(PREDICTORS).union(*PREDICTORS.values()))
MIN_COMPANIES = 50


def load_events(store, record, fields, meter):
    diagnostics = Counter()
    rows = []
    for raw_symbol, stamp, period, basis, values, conflicts in vendor_original_events(
            store, record, fields, None, None, meter, 0, diagnostics):
        symbol = canonical_symbol(raw_symbol)
        if (basis != "consolidated" or not symbol or symbol.endswith(".BJ")
                or symbol.startswith(("900", "200"))):
            continue
        row = {"symbol": symbol, "period_end": period, "available_at": stamp, "conflicts": conflicts}
        row.update({field: values.get(field, np.nan) for field in fields})
        rows.append(row)
    frame = pd.DataFrame(rows)
    if frame.empty or frame.duplicated(["symbol", "period_end"]).any():
        raise ValueError("供应商财务首发记录为空或规范化证券键有歧义")
    frame["period_end"] = pd.to_datetime(frame.period_end)
    frame["available_at"] = pd.to_datetime(frame.available_at, unit="ns", utc=True)
    return frame, dict(diagnostics)


def prepare_events(indicators, balances):
    types = balances[["symbol", "period_end", "available_at", "comp_type"]]
    frame = indicators.merge(types, on=["symbol", "period_end"], suffixes=("", "_type"), how="left",
                             validate="one_to_one")
    frame["comp_type"] = frame.comp_type.where(frame.available_at_type.le(frame.available_at))
    return frame.drop(columns="available_at_type").sort_values(["available_at", "symbol", "period_end"],
                                                               ignore_index=True)


def previous_year(frame, field):
    previous = frame[["symbol", "period_end", "available_at", field]].copy()
    previous["period_end"] += pd.DateOffset(years=1)
    prior = frame[["symbol", "period_end", "available_at"]].merge(
        previous, on=["symbol", "period_end"], how="left", suffixes=("", "_prior"), validate="one_to_one")
    return prior[field].where(prior.available_at_prior.lt(prior.available_at))


def fit_model(x, y, symbols):
    n, width = x.shape
    companies = len(np.unique(symbols))
    if n < max(120, 20 * (width + 1)) or companies < MIN_COMPANIES:
        return None, "insufficient_donors"
    low, high = np.quantile(x, [.01, .99], axis=0)
    y_low, y_high = np.quantile(y, [.01, .99])
    clipped = np.clip(x, low, high)
    center, scale = clipped.mean(axis=0), clipped.std(axis=0)
    varying = scale > 0
    if not varying.any():
        return None, "constant_predictors"
    safe = np.where(varying, scale, 1.)
    design = np.column_stack((np.ones(n), (clipped - center) / safe))
    beta, _, rank, _ = np.linalg.lstsq(design, np.clip(y, y_low, y_high), rcond=1e-9)
    if rank != 1 + varying.sum():
        return None, "collinear_predictors"
    return {"n": n, "companies": companies, "low": low, "high": high, "center": center, "scale": safe,
            "beta": beta, "median": float(np.median(y))}, None


def predict(model, x):
    # Score on the donor support. Extreme observed inputs use the fitted tail boundary.
    clipped = np.clip(x, model["low"], model["high"])
    return model["beta"][0] + (clipped - model["center"]) / model["scale"] @ model["beta"][1:]


def impute(frame, meter, progress=lambda _: None):
    panel = frame[["symbol", "period_end", "available_at", *PREDICTORS]].copy()
    local = frame.available_at.dt.tz_convert("Asia/Shanghai").dt.tz_localize(None)
    months = local.dt.to_period("M").dt.to_timestamp()
    fiscal = frame.period_end.dt.quarter.to_numpy()
    applicable = frame.comp_type.eq(1).to_numpy() & frame.period_end.dt.is_quarter_end.to_numpy()
    symbols = frame.symbol.to_numpy(dtype=str)
    model_rows, audit, checks = [], [], []
    for field, controls in PREDICTORS.items():
        meter.check()
        y = frame[field].to_numpy(dtype=float)
        history = frame.copy(deep=False)
        history[field] = frame[field].where(applicable)
        lag = previous_year(history, field).to_numpy(dtype=float)
        features = np.column_stack((frame[list(controls)].to_numpy(dtype=float), lag))
        finite = np.isfinite(features)
        conflicts = np.array([field in names for names in frame.conflicts], dtype=bool)
        missing = ~np.isfinite(y)
        status = np.full(len(frame), "observed", dtype=object)
        status[missing] = "no_comparable_company_type"
        status[missing & frame.comp_type.notna().to_numpy() & ~applicable] = "outside_comparable_scope"
        status[missing & applicable] = "insufficient_predictors"
        status[missing & conflicts] = "conflicting_vintage"
        n = np.zeros(len(frame), dtype=np.int64)
        now_value = y.copy()
        model_id = np.full(len(frame), "", dtype=object)
        hashed = pd.util.hash_pandas_object(frame[["symbol", "period_end"]], index=False).to_numpy()
        validate = applicable & ~missing & (hashed % 20 == 0)
        target = applicable & (missing | validate) & ~conflicts
        mask = finite @ (1 << np.arange(features.shape[1]))
        batches = pd.DataFrame({"month": months, "quarter": fiscal, "mask": mask}).loc[target]
        prior_mask = applicable & ~missing & finite[:, :-1].all(axis=1)
        for (month, quarter), group in batches.groupby(["month", "quarter"], sort=True):
            meter.check()
            prior = prior_mask & (fiscal == quarter) & local.lt(month).to_numpy() & (
                local.ge(month - pd.DateOffset(years=5)).to_numpy())
            for key, candidates in group.groupby("mask"):
                take = candidates.index.to_numpy()
                columns = np.flatnonzero(key & (1 << np.arange(features.shape[1])))
                lagged = len(controls) in columns
                if len(columns) < 2:
                    continue
                train = np.flatnonzero(prior & finite[:, -1] if lagged else prior)
                model, failure = fit_model(features[np.ix_(train, columns)], y[train], symbols[train])
                selected = take[missing[take]]
                if failure:
                    status[selected] = failure
                    n[selected] = len(train)
                    continue
                ident = f"{field}-{month:%Y%m}-q{quarter}-m{key}"
                pred = predict(model, features[np.ix_(take, columns)])
                estimate = pred[missing[take]]
                got = np.isfinite(estimate)
                now_value[selected[got]] = estimate[got]
                model_id[selected[got]] = ident
                status[selected] = np.where(got, "conditional_mean_lag" if lagged else "conditional_mean",
                                            "nonfinite_estimate")
                n[selected] = len(train)
                names = [(*controls, "prior_year_same_quarter")[j] for j in columns]
                model_rows.append({"model_id": ident, "feature": field, "fit_cutoff": str(month.date()),
                                   "train_first": str(local.iloc[train].min().date()),
                                   "train_last": str(local.iloc[train].max().date()), "predictors": names,
                                   **{name: value.tolist() if isinstance(value, np.ndarray) else value
                                      for name, value in model.items()}})
                val = take[validate[take]]
                if len(val):
                    checks.append(pd.DataFrame({"feature": field, "year": local.iloc[val].dt.year.to_numpy(),
                                               "observed": y[val], "prediction": pred[validate[take]],
                                               "cohort_median": model["median"], "real_lag": lag[val],
                                               "model_id": ident}))
        panel[field] = now_value
        event = frame.loc[missing, ["symbol", "period_end", "available_at", "comp_type"]].copy()
        event["year"] = local.loc[missing].dt.year
        event["feature"] = field
        event["status"] = status[missing]
        event["estimate"] = now_value[missing]
        event["model_id"] = model_id[missing]
        event["donor_rows"] = n[missing]
        audit.append(event)
        progress({"feature": field, "missing": int(missing.sum()), "filled": int(np.isfinite(now_value[missing]).sum())})
    return panel, pd.concat(audit, ignore_index=True), model_rows, pd.concat(checks, ignore_index=True) if checks else pd.DataFrame()


def asof_panel(panel):
    ordered = panel.sort_values(["symbol", "available_at", "period_end"])
    prior = ordered.groupby("symbol").period_end.cummax()
    visible = ordered.loc[ordered.period_end.eq(prior)].drop_duplicates(["symbol", "available_at"], keep="last")
    return visible.assign(timestamp=visible.available_at)
