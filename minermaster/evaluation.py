"""Causal panel evaluation, executed positions, and exact user-defined metrics."""
from dataclasses import asdict, dataclass
import math

import numpy as np
import pandas as pd


@dataclass(frozen=True)
class EvaluationConfig:
    mode: str = "cross_sectional"
    horizon: int = 5
    reference_price: str = "close"
    execution_price: str = "close"
    execution_delay: int = 1
    holding_period: int = 5
    rebalance_interval: int = 5
    schedule: str = "whole"
    groups: int = 5
    book_size: float = 10_000_000
    capital: float = 10_000_000
    currency: str = "CNY"
    timezone: str = "Asia/Shanghai"
    cost_mode: str = "gross"
    commission_bps: float = 0
    slippage_bps: float = 0
    financing_annual: float = 0
    funding_daily: float = 0
    position_mode: str = "long_short"
    direction: int = 1
    ic_window: int = 20
    min_samples: int = 3
    correlation_aggregation: str = "by_dimension"
    train_end: str = ""
    validation_start: str = ""
    validation_end: str = ""
    test_start: str = ""
    test_end: str = ""
    report_start: str = ""
    report_end: str = ""
    multiplier: float = 1
    training_sample: bool = False

    def validate(self):
        periods = (self.horizon, self.holding_period, self.rebalance_interval, self.execution_delay, self.groups, self.ic_window, self.min_samples)
        if any(type(n) is not int for n in periods):
            raise ValueError("周期、窗口和分组数量必须为整数")
        numeric = (self.book_size, self.capital, self.multiplier, self.commission_bps, self.slippage_bps, self.financing_annual, self.funding_daily)
        if not all(np.isfinite(v) for v in numeric):
            raise ValueError("资金和成本参数必须为有限数值")
        if self.mode not in ("cross_sectional", "time_series") or self.schedule not in ("whole", "staggered"):
            raise ValueError("研究或调仓模式无效")
        if self.cost_mode not in ("gross", "net") or self.position_mode not in ("long_short", "long_only"):
            raise ValueError("收益或仓位模式无效")
        if min(self.horizon, self.holding_period, self.rebalance_interval, self.execution_delay) < 1:
            raise ValueError("周期和执行延迟必须为正整数；收盘信号不可同收盘成交")
        if self.schedule == "staggered" and self.holding_period % self.rebalance_interval:
            raise ValueError("等额错峰要求持有周期能被启动间隔整除")
        if self.groups < 2 or self.min_samples < 3 or self.ic_window < self.min_samples:
            raise ValueError("分组、窗口或有效样本数无效")
        if self.book_size <= 0 or self.capital <= 0 or self.multiplier <= 0 or self.direction not in (-1, 1):
            raise ValueError("资金、合约乘数或方向无效")
        if min(self.commission_bps, self.slippage_bps, self.financing_annual) < 0:
            raise ValueError("成本不能为负")
        if self.correlation_aggregation not in ("by_dimension", "pooled"):
            raise ValueError("相关性聚合方式无效")
        if not self.train_end or not self.test_start or not self.test_end:
            raise ValueError("必须指定 train_end、test_start、test_end")
        if self.training_sample:
            if (utc(self.test_end) != utc(self.train_end) or utc(self.test_start) >= utc(self.train_end)
                    or self.validation_start or self.validation_end or self.report_start or self.report_end):
                raise ValueError("训练评估范围必须止于训练截止")
        elif not utc(self.train_end) < utc(self.test_start) < utc(self.test_end):
            raise ValueError("训练和测试区间须有序且不重叠")
        if bool(self.validation_start) != bool(self.validation_end):
            raise ValueError("验证起止时间必须同时提供")
        if self.validation_start and not utc(self.train_end) < utc(self.validation_start) < utc(self.validation_end) < utc(self.test_start):
            raise ValueError("验证区间须位于训练与测试之间")
        if bool(self.report_start) != bool(self.report_end):
            raise ValueError("保留区间起止须同时提供")
        if self.report_start and not utc(self.test_end) < utc(self.report_start) < utc(self.report_end):
            raise ValueError("独立保留区间须在测试之后")
        return self


def utc(value):
    stamp = pd.Timestamp(value)
    return stamp.tz_localize("UTC") if stamp.tz is None else stamp.tz_convert("UTC")


def forward_labels(prices, horizon, *, delay=0, start=None, end):
    """Index returns by signal time, using only prices inside the declared split."""
    times = pd.Series(prices.index, index=prices.index)
    departure, arrival = times.shift(-delay), times.shift(-(delay + horizon))
    first, last = prices.shift(-delay), prices.shift(-(delay + horizon))
    in_scope = times.le(utc(end))
    if start:
        in_scope &= times.ge(utc(start))
    valid = in_scope & departure.le(utc(end)) & arrival.le(utc(end))
    if start:
        valid &= departure.ge(utc(start)) & arrival.ge(utc(start))
    target = (last / first - 1).where((first > 0) & (last > 0) &
                                     np.isfinite(first) & np.isfinite(last))
    target.loc[~valid] = np.nan
    return target, int((in_scope & ~valid).sum())


def ic_decay(signal, prices, config, meter=None, *, periods=20):
    """Signed IC for each marginal return after entry, on the report interval only."""
    keep = (prices.index >= utc(config.test_start)) & (prices.index <= utc(config.test_end))
    quotes = prices.loc[keep]
    scores = clean_signal(signal.reindex_like(quotes))
    returns = (quotes / quotes.shift(1) - 1).where(quotes.gt(0) & quotes.shift(1).gt(0))
    returns = returns.replace([np.inf, -np.inf], np.nan)
    rows = []
    for lag in range(1, periods + 1):
        if meter:
            meter.check(quotes.size * 32)
        target = returns.shift(-config.execution_delay - lag)
        if config.mode == "cross_sectional":
            series = row_correlations(scores, target, config.min_samples)
        else:
            series = scores.rolling(config.ic_window, min_periods=config.min_samples).corr(target).mean(axis=1)
        rows.append({"lag": lag, "ic": finite(series.mean()), "periods": int(series.count()),
                     "samples": int((scores.notna() & target.notna()).sum().sum())})
    return {"delay": config.execution_delay, "points": rows}


def finite(value):
    return float(value) if value is not None and np.isfinite(value) else None


def fitness(sharpe, returns, turnover):
    if any(finite(v) is None for v in (sharpe, returns, turnover)) or turnover < 0:
        return None
    return float(sharpe * math.sqrt(abs(returns) / max(turnover, .125)))


def correlation(a, b, method="pearson", min_samples=3):
    aligned = pd.concat([a, b], axis=1).dropna()
    if len(aligned) < min_samples or aligned.iloc[:, 0].nunique() < 2 or aligned.iloc[:, 1].nunique() < 2:
        return None
    return finite(aligned.iloc[:, 0].corr(aligned.iloc[:, 1], method=method))


def row_correlations(factor, target, min_samples, ranks=False):
    """Correlate paired observations without constructing a pandas object per date."""
    from scipy.stats import rankdata

    left, right = factor.to_numpy(dtype=float, copy=False), target.to_numpy(dtype=float, copy=False)
    result = np.full(len(left), np.nan)
    for i, (a, b) in enumerate(zip(left, right)):
        valid = np.isfinite(a) & np.isfinite(b)
        if valid.sum() < min_samples:
            continue
        x, y = a[valid], b[valid]
        if x.min() == x.max() or y.min() == y.max():
            continue
        if ranks:
            x, y = rankdata(x), rankdata(y)
        x -= x.mean()
        y -= y.mean()
        scale = np.sqrt(np.dot(x, x) * np.dot(y, y))
        if scale:
            result[i] = np.dot(x, y) / scale
    return pd.Series(result, index=factor.index)


def rolling_rank_ic(factor, target, window, min_samples):
    from numpy.lib.stride_tricks import sliding_window_view
    from scipy.stats import rankdata

    rows = len(factor)
    if not rows:
        return pd.Series(index=factor.index, dtype=float)
    sums, counts = np.zeros(rows), np.zeros(rows, dtype=int)
    # Limit temporary ranking arrays even for high-frequency, wide panels.
    window = min(window, rows)
    block = max(1, 65_536 // window)
    for name in factor:
        x, y = (sliding_window_view(np.pad(frame[name].to_numpy(dtype=float), (window - 1, 0),
                                           constant_values=np.nan), window) for frame in (factor, target))
        for start in range(0, rows, block):
            section = slice(start, start + block)
            paired = ~np.isnan(x[section]) & ~np.isnan(y[section])
            n = paired.sum(axis=1)
            enough = n >= min_samples
            if not enough.any():
                continue
            mask = paired[enough]
            center = (n[enough, None] + 1) / 2
            a, b = (np.where(mask, rankdata(np.where(mask, array[section][enough], np.nan),
                                          axis=1, nan_policy="omit") - center, 0)
                    for array in (x, y))
            denominator = np.sqrt(np.einsum("ij,ij->i", a, a) * np.einsum("ij,ij->i", b, b))
            good = denominator > 0
            indices = np.flatnonzero(enough)[good] + start
            sums[indices] += np.einsum("ij,ij->i", a, b)[good] / denominator[good]
            counts[indices] += 1
    return pd.Series(np.divide(sums, counts, out=np.full(rows, np.nan), where=counts > 0), index=factor.index)


def ic_report(factor, target, config):
    if config.mode == "cross_sectional":
        pearson = row_correlations(factor, target, config.min_samples)
        rank = row_correlations(factor, target, config.min_samples, ranks=True)
        rolling = pearson.rolling(config.ic_window, min_periods=config.min_samples).mean()
        per_asset = None
    else:
        per_asset = {s: correlation(factor[s], target[s], "pearson", config.min_samples) for s in factor}
        pearson_by_asset = factor.rolling(config.ic_window, min_periods=config.min_samples).corr(target)
        pearson = pearson_by_asset.mean(axis=1)
        rank = rolling_rank_ic(factor, target, config.ic_window, config.min_samples)
        rolling = pearson
    from .screening import ratio
    return {"icir": ratio(pearson), "rank_icir": ratio(rank), "ic": finite(pearson.mean()), "rank_ic": finite(rank.mean()),
            "ic_series": series_records(pearson), "rank_ic_series": series_records(rank),
            "rolling_ic": series_records(rolling), "per_asset_ic": per_asset}


def series_records(series):
    return [{"timestamp": str(t), "value": finite(v)} for t, v in series.items()]


def drawdown_details(cumulative_pnl, capital):
    values = np.r_[capital, capital + cumulative_pnl.to_numpy()]
    running_peak = np.maximum.accumulate(values)
    drawdown = values / running_peak - 1
    trough = int(np.argmin(drawdown))
    peak = int(np.flatnonzero(values[:trough + 1] == running_peak[trough])[-1])
    recovered = np.flatnonzero(values[trough:] >= values[peak]) if trough else np.array([0])
    restored = int(trough + recovered[0]) if len(recovered) else None

    def point(i):
        return {"timestamp": str(cumulative_pnl.index[i - 1]) if i else None,
                "pnl": float(cumulative_pnl.iloc[i - 1]) if i else 0., "initial": i == 0}

    return {"max_dd": float(-drawdown[trough]), "max_dd_recovery": None if restored is None else restored - peak,
            "recovery_status": "recovered" if restored is not None else "unrecovered",
            "elapsed_recovery_bars": len(cumulative_pnl) - peak,
            "drawdown": {"status": "none"} if trough == 0 else
            {"status": "unrecovered" if restored is None else "recovered", "peak": point(peak),
             "trough": point(trough), "recovery": None if restored is None else point(restored)}}


def restore_drawdown(report):
    strategy = report["strategy"]
    if "drawdown" not in strategy:
        pnl = strategy.get("pnl") or []
        capital = report.get("config", {}).get("capital")
        if pnl and capital and all(point.get("value") is not None and point.get("timestamp") for point in pnl):
            series = pd.Series([point["value"] for point in pnl], index=[point["timestamp"] for point in pnl])
            strategy["drawdown"] = drawdown_details(series, capital)["drawdown"]
        else:
            strategy["drawdown"] = {"status": "unavailable"}
    return report


def performance(bar_pnl, turnover, closed_trades, config, *, trade_counts=None):
    cumulative_pnl = bar_pnl.cumsum()
    daily_pnl = bar_pnl.groupby(bar_pnl.index.tz_convert(config.timezone).normalize()).sum()
    prior = config.capital + daily_pnl.cumsum().shift(1, fill_value=0)
    daily = daily_pnl / prior.where(prior > 0)
    clean = daily.dropna()
    ann = finite(np.prod(1 + clean) ** (252 / len(clean)) - 1) if len(clean) and (1 + clean > 0).all() else None
    sd = clean.std(ddof=1)
    sharpe = finite(np.sqrt(252) * clean.mean() / sd) if sd > 0 else None
    risk = drawdown_details(cumulative_pnl, config.capital)
    max_dd = risk["max_dd"]
    turns = turnover.groupby(turnover.index.tz_convert(config.timezone).normalize()).sum().reindex(daily_pnl.index, fill_value=0)
    mean_turn = float(turns.mean()) if len(turns) else 0.
    completed, wins = trade_counts if trade_counts is not None else (
        len(closed_trades), sum(t["pnl"] > 0 for t in closed_trades))
    return {"returns": ann, "sharpe": sharpe, **risk,
            "calmar": finite(ann / max_dd) if ann is not None and max_dd else None,
            "winning_rate": wins / completed if completed else None,
            "turnover": mean_turn, "fitness": fitness(sharpe, ann, mean_turn),
            "pnl": series_records(cumulative_pnl), "daily_returns": series_records(daily),
            "daily_turnover": series_records(turns), "completed_trades": completed}


def target_weights(signal, valid, config, group):
    if group is not None:
        members = valid & (signal == group)
        return members / max(1, int(members.sum()))
    selected = np.flatnonzero(valid & ~pd.isna(signal))
    weights = np.zeros(len(signal))
    if not selected.size:
        return weights
    scores = signal[selected] * config.direction
    if config.mode == "time_series":
        signs = np.sign(scores)
        weights[selected] = (np.maximum(signs, 0) if config.position_mode == "long_only" else signs) / selected.size
    else:
        count = max(1, selected.size // config.groups)
        order = selected[np.argsort(scores, kind="stable")]
        if config.position_mode == "long_only":
            weights[order[-count:]] = 1 / count
        elif selected.size >= 2:
            weights[order[-count:]] = .5 / count
            weights[order[:count]] = -.5 / count
    return weights


def backtest(factor, prices, config, *, group=None, meter=None, aligned=False, with_metrics=False, trade_details=True):
    """Close-executed target shares; mark existing shares before each rebalance."""
    config.validate()
    prices = prices.sort_index()
    eligibility = prices.attrs.get("entry_eligibility")
    entry_mask = (eligibility.panel.reindex(index=prices.index, columns=prices.columns, fill_value=False)
                  .to_numpy(dtype=bool, copy=False)) if eligibility is not None else None
    signals = factor.reindex(index=prices.index, columns=prices.columns, copy=False).to_numpy(copy=False)
    select = (prices.index >= utc(config.test_start)) & (prices.index <= utc(config.test_end))
    indices = np.flatnonzero(select)
    if len(indices) < 2:
        raise ValueError("测试区间价格不足")
    n_sleeves = config.holding_period // config.rebalance_interval if config.schedule == "staggered" else 1
    holdings = np.zeros((n_sleeves, len(prices.columns)))
    entries = [{} for _ in range(n_sleeves)]
    ages = [None] * n_sleeves
    pending_exits = [set() for _ in range(n_sleeves)]
    deferred = 0
    pnl = np.zeros(len(indices))
    turnover = np.zeros_like(pnl)
    fee_series = np.zeros_like(pnl)
    traces, completed = [], []
    closed_count = wins = 0
    quotes = prices.to_numpy(copy=False)
    if quotes.dtype.kind == "O":
        quotes = prices.to_numpy(dtype=float, na_value=np.nan)
    valuation = np.full(len(prices.columns), np.nan)
    symbols = list(prices.columns)
    rate = (config.commission_bps + config.slippage_bps) / 10000 if config.cost_mode == "net" else 0
    for step, i in enumerate(indices):
        if meter is not None and step % 32 == 0:
            meter.check()
        current = quotes[i]
        valid = (current > 0) & np.isfinite(current)
        previous = valuation
        valuation = np.where(valid, current, previous)
        if step:
            shares = holdings.sum(axis=0)
            invested = shares != 0
            marked, prior = valuation[invested], previous[invested]
            if np.isnan(marked).any() or np.isnan(prior).any():
                raise ValueError("持仓缺少有效估值")
            shares = shares[invested]
            pnl[step] = (shares * (marked - prior) * config.multiplier).sum()
            if config.cost_mode == "net":
                delta = prices.index[i] - prices.index[indices[step - 1]]
                days = max(0., delta.total_seconds() / 86400)
                notionals = shares * marked * config.multiplier
                gross, signed_notional = np.abs(notionals).sum(), notionals.sum()
                financing = (gross * config.financing_annual / 252 + signed_notional * config.funding_daily) * days
                pnl[step] -= financing
                fee_series[step] += financing

        due = []
        for sleeve in range(n_sleeves):
            if ages[sleeve] is not None and step - ages[sleeve] >= config.holding_period:
                due.append((sleeve, False))
        anchor = step - config.execution_delay if aligned else step
        opening = anchor >= 0 and anchor % config.rebalance_interval == 0 and i >= config.execution_delay
        if aligned and config.schedule == "whole" and ages[0] is not None and step - ages[0] < config.holding_period:
            opening = False
        open_sleeve = (anchor // config.rebalance_interval) % n_sleeves if opening else None
        if opening:
            due = [(s, o) for s, o in due if s != open_sleeve] + [(open_sleeve, True)]
        if step == len(indices) - 1:
            due = [(s, False) for s in range(n_sleeves)]
        scheduled = {sleeve for sleeve, _ in due}
        deferred_only = [(sleeve, False) for sleeve, pending in enumerate(pending_exits)
                         if pending and sleeve not in scheduled and valid[list(pending)].any()]
        due.extend(deferred_only)
        stamp = str(prices.index[i]) if due and group is None else None
        for sleeve, reopen in due:
            target = holdings[sleeve]
            pending = pending_exits[sleeve]
            closing = np.flatnonzero(target != 0) if sleeve in scheduled else np.array(sorted(pending), dtype=int)
            tradable = valid[closing]
            still_locked = set(closing[~tradable])
            deferred += len(still_locked - pending)
            pending.update(still_locked)
            closing = closing[tradable]
            close_prices = current[closing]
            close_shares = target[closing]
            gross_exit = np.abs(close_shares * close_prices * config.multiplier)
            pending.difference_update(closing)
            if group is None:
                for symbol, price, shares, exit_notional in zip(closing, close_prices, close_shares, gross_exit):
                    entry = entries[sleeve].pop(symbol)
                    profit = float(shares * (price - entry["price"]) * config.multiplier - entry["fee"] - exit_notional * rate)
                    closed_count += 1
                    wins += profit > 0
                    if trade_details:
                        completed.append({"symbol": symbols[symbol], "entry": entry["time"], "exit": stamp, "pnl": profit})
            target[closing] = 0
            gross_entry = 0.
            if reopen:
                allowed = valid if entry_mask is None else valid & entry_mask[i]
                w = target_weights(signals[i - config.execution_delay], allowed, config, group)
                locked = np.nansum(np.abs(target) * valuation * config.multiplier)
                room = max(0., config.book_size / n_sleeves - locked)
                opening_positions = np.flatnonzero(w)
                prices_at_entry = current[opening_positions]
                shares_at_entry = w[opening_positions] * room / (prices_at_entry * config.multiplier)
                opened_notional = np.abs(shares_at_entry * prices_at_entry * config.multiplier)
                gross_entry = float(opened_notional.sum())
                if group is None:
                    for symbol, price, shares, notional in zip(opening_positions, prices_at_entry, shares_at_entry, opened_notional):
                        if shares != 0:
                            entries[sleeve][symbol] = {"price": float(price), "time": stamp, "fee": float(notional * rate)}
                target[opening_positions] += shares_at_entry
                ages[sleeve] = step
            elif sleeve in scheduled:
                ages[sleeve] = None
            # Batch close and new entry are explicit; no hidden cross-sleeve netting.
            notional = float(gross_exit.sum()) + gross_entry
            turnover[step] += notional / config.book_size
            fees = notional * rate
            pnl[step] -= fees
            fee_series[step] += fees
            if group is None and trade_details:
                traces.append({"timestamp": stamp, "sleeve": sleeve, "reopen": reopen,
                               "notional": notional, "gross": float(np.nansum(np.abs(target) * valuation * config.multiplier))})
    index = prices.index[select]
    pnl = pd.Series(pnl, index=index)
    turnover = pd.Series(turnover, index=index)
    if group is not None:
        curve = [{"timestamp": None, "value": 1., "initial": True}, *series_records(1 + pnl.cumsum() / config.capital)]
        if with_metrics:
            full = performance(pnl, turnover, completed, config)
            return curve, {name: full[name] for name in ("returns", "sharpe", "max_dd", "turnover")}
        return curve
    return {**performance(pnl, turnover, completed, config, trade_counts=(closed_count, wins)),
            **({"trades": completed, "schedule_events": traces} if trade_details else {}),
            "costs": series_records(pd.Series(fee_series, index=index)), "execution_model": "bar_price_with_delay",
            "deferred_exits": deferred, "unclosed_positions": sum(len(items) for items in entries),
            "execution_price_field": config.execution_price, "execution_delay_bars": config.execution_delay}


def clean_signal(factor):
    result = factor.replace([np.inf, -np.inf], np.nan)
    return result if factor.attrs.get("preserve_missing") else result.fillna(0)


def evaluate(factor, prices, config, execution_prices=None, *, aligned=False, purpose="selection_test", meter=None):
    config.validate()
    factor = factor.reindex_like(prices).replace([np.inf, -np.inf], np.nan)
    filled = factor.isna()
    preserve_missing = factor.attrs.get("preserve_missing", False)
    factor = clean_signal(factor)
    test = (prices.index >= utc(config.test_start)) & (prices.index <= utc(config.test_end))
    target, excluded = forward_labels(prices, config.horizon, delay=config.execution_delay if aligned else 0,
                                      start=config.test_start, end=config.test_end)
    test_factor, test_target = factor.loc[test], target.loc[test]
    ic = ic_report(test_factor, test_target, config)
    quantiles = quantile_membership(factor, test_factor, config)
    group_returns, group_summary = {}, {}
    for group in range(1, config.groups + 1):
        selected = test_target.where(quantiles == group)
        group_returns[str(group)] = series_records(selected.mean(axis=1))
        count = selected.count().sum()
        group_summary[str(group)] = finite(np.nansum(selected.to_numpy()) / count) if count else None
    return {**ic, "strategy": backtest(factor, prices if execution_prices is None else execution_prices, config,
                                       aligned=aligned, meter=meter), "group_returns": group_returns, "group_summary": group_summary,
            "fill_count": 0 if preserve_missing else int(filled.loc[test].sum().sum()),
            **({"excluded_missing_signals": int(filled.loc[test].sum().sum())} if preserve_missing else {}),
            "config": {k: v for k, v in asdict(config).items() if k != "training_sample" or v},
            "purpose": purpose,
            **({"label_version": 2, "boundary_exclusions": excluded} if aligned else {}),
            "attribution": {"status": "unavailable", "reason": "未提供 Barra 模型、暴露和因子收益"}}


def quantile_membership(factor, signals, config):
    if config.mode == "cross_sectional":
        return np.ceil(signals.rank(axis=1, pct=True, method="first") * config.groups)
    train = factor.loc[factor.index <= utc(config.train_end)]
    if len(train) < config.min_samples:
        raise ValueError("时序分组训练样本不足")
    boundaries = train.quantile(np.arange(1, config.groups) / config.groups)
    membership = pd.DataFrame({c: np.searchsorted(boundaries[c].to_numpy(), signals[c], side="right") + 1
                               for c in factor}, index=signals.index)
    return membership.where(signals.notna()) if signals.attrs.get("preserve_missing") else membership


def group_net_value(factor, prices, config, meter, *, aligned=False, with_metrics=False):
    factor = clean_signal(factor.reindex_like(prices))
    bars = ((prices.index >= utc(config.test_start)) & (prices.index <= utc(config.test_end))).sum()
    bytes_reserved = int(config.groups * (bars + 1) * 256)
    meter.check(bytes_reserved + prices.size * 8 * 8)
    meter.output(bytes_reserved)
    groups = quantile_membership(factor, factor, config)
    curves, metrics = {}, {}
    for group in range(1, config.groups + 1):
        meter.check()
        result = backtest(groups, prices, config, group=group, meter=meter, aligned=aligned, with_metrics=with_metrics)
        if with_metrics:
            curves[str(group)], metrics[str(group)] = result
        else:
            curves[str(group)] = result
    return (curves, metrics) if with_metrics else curves


def barra_attribution(weights, exposures, factor_returns, realized_returns, model):
    if not model or not exposures or factor_returns.empty:
        return {"status": "unavailable", "reason": "缺少风险模型输入"}
    contributions = {}
    if not np.isfinite(weights.to_numpy()).all() or not realized_returns.reindex(weights.index).notna().all():
        raise ValueError("持仓或实际收益含缺失或无效值")
    for factor, exposure in exposures.items():
        if factor not in factor_returns:
            raise ValueError(f"缺少因子收益: {factor}")
        if not weights.index.equals(exposure.index) or not weights.columns.equals(exposure.columns):
            raise ValueError("风险暴露与持仓索引不一致")
        if not np.isfinite(exposure.to_numpy()).all() or not factor_returns[factor].reindex(weights.index).notna().all():
            raise ValueError("风险暴露或因子收益不完整")
        contributions[factor] = (weights * exposure).sum(axis=1) * factor_returns[factor].reindex(weights.index)
    summed = pd.DataFrame(contributions).sum(axis=1, min_count=len(contributions))
    residual = realized_returns.reindex(weights.index) - summed
    return {"status": "available", "model": model,
            "contributions": {f: series_records(v) for f, v in contributions.items()}, "residual": series_records(residual)}
