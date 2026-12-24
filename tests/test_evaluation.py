import numpy as np
import pandas as pd
import pytest
from minermaster.evaluation import EvaluationConfig, backtest, barra_attribution, evaluate, fitness, performance
from dataclasses import replace


def config(**kwargs):
    return EvaluationConfig(train_end="2023-12-31", test_start="2024-01-01", test_end="2024-01-20", **kwargs)


def test_exact_fitness():
    assert fitness(2, .125, .05) == 2
    assert fitness(-2, -.2, .2) == -2
    assert fitness(None, .2, .2) is None


def test_compound_drawdown_turnover_and_trade_win():
    dates = pd.date_range("2024-01-01", periods=3, tz="UTC")
    cfg = config()
    pnl = pd.Series([1_000_000., -2_000_000., 0.], index=dates)
    turns = pd.Series([1., 2., 0.], index=dates)
    report = performance(pnl, turns, [{"pnl": 1}, {"pnl": -1}], cfg)
    assert report["turnover"] == 1
    assert report["winning_rate"] == .5
    assert report["max_dd"] == pytest.approx(2/11)
    assert report["max_dd_recovery"] is None
    assert report["returns"] == pytest.approx(.9 ** 84 - 1)


def test_whole_vs_staggered_shared_book_and_delay():
    dates = pd.date_range("2023-12-20", periods=45, tz="UTC")
    prices = pd.DataFrame({"A": np.arange(100., 145.), "B": np.arange(200., 245.)}, index=dates)
    factor = pd.DataFrame({"A": 1., "B": -1.}, index=dates)
    whole = backtest(factor, prices, config())
    opens = [x for x in whole["schedule_events"] if x["reopen"]]
    assert [pd.Timestamp(x["timestamp"]).day for x in opens][:3] == [1, 6, 11]
    staggered = backtest(factor, prices, config(schedule="staggered", rebalance_interval=1))
    opens = [x for x in staggered["schedule_events"] if x["reopen"]]
    assert [x["sleeve"] for x in opens[:7]] == [0, 1, 2, 3, 4, 0, 1]
    assert all(x["gross"] == pytest.approx(2_000_000) for x in opens)
    net = backtest(factor, prices, config(cost_mode="net", commission_bps=10))
    assert net["pnl"][-1]["value"] < whole["pnl"][-1]["value"]


def test_zero_prices_never_execute():
    dates = pd.date_range("2023-12-20", periods=45, tz="UTC")
    prices = pd.DataFrame({"A": 0., "B": 100.}, index=dates)
    factor = pd.DataFrame({"A": 1., "B": 0.}, index=dates)
    report = backtest(factor, prices, config())
    assert all(t["symbol"] != "A" for t in report["trades"])
    with pytest.raises(ValueError, match="延迟"):
        config(execution_delay=0).validate()


def test_missing_exit_is_deferred_and_unclosed_position_is_reported():
    dates = pd.date_range("2023-12-29", periods=24, tz="UTC")
    price = pd.DataFrame({"A": 100., "B": 100., "C": 100.}, index=dates)
    factor = pd.DataFrame({"A": 1., "B": .5, "C": 0.}, index=dates)
    price.loc["2024-01-06", "A"] = np.nan
    price.loc["2024-01-07", "A"] = 110.
    price.loc["2024-01-20", "A"] = np.nan
    result = backtest(factor, price, config(position_mode="long_only"))
    assert result["deferred_exits"] == 2
    assert result["unclosed_positions"] == 1
    trades = [trade for trade in result["trades"] if trade["symbol"] == "A"]
    assert trades[0]["exit"].startswith("2024-01-07")
    assert trades[0]["pnl"] == pytest.approx(1_000_000)
    assert all(not trade["exit"].startswith("2024-01-20") for trade in trades)


def test_fast_row_ic_matches_pairwise_reference():
    from minermaster.evaluation import correlation, row_correlations
    left = pd.DataFrame([[1., 1., 3., 4., 8.], [1., 1., 1., 1., 1.], [1., 2., 3., np.nan, np.nan]])
    right = pd.DataFrame([[8., 4., np.nan, 1., 1.], [1., 2., 3., 4., 5.], [8., 7., 6., 5., 4.]])
    for method in ("pearson", "spearman"):
        expected = pd.Series([correlation(a, b, method) for (_, a), (_, b) in zip(left.iterrows(), right.iterrows())])
        pd.testing.assert_series_equal(row_correlations(left, right, 3, ranks=method == "spearman"), expected)


def test_rolling_rank_ic_matches_paired_windows():
    from minermaster.evaluation import correlation, rolling_rank_ic

    factor = pd.DataFrame({"a": [1, 2, 2, 3, 0, 2, np.nan, 1], "b": [1, 1, 1, 1, 2, 3, 4, 4]})
    target = pd.DataFrame({"a": [3, 3, 2, 1, np.nan, 2, 0, 3], "b": [0, 2, 1, np.nan, 3, 3, 2, 0]})
    expected = pd.DataFrame({
        col: [correlation(factor[col].iloc[max(0, i-3):i+1], target[col].iloc[max(0, i-3):i+1], "spearman")
              for i in range(len(factor))]
        for col in factor
    }).mean(axis=1)
    pd.testing.assert_series_equal(rolling_rank_ic(factor, target, 4, 3), expected)


def test_cross_section_and_label_boundary():
    dates = pd.date_range("2023-12-01", periods=60, tz="UTC")
    prices = pd.DataFrame({str(i): (1 + .001*i)**np.arange(60)*100 for i in range(1, 7)}, index=dates)
    factor = pd.DataFrame({str(i): float(i) for i in range(1, 7)}, index=dates)
    report = evaluate(factor, prices, config())
    assert report["ic"] > .99
    assert len(report["group_returns"]) == 5
    assert all(x["value"] is None for x in report["ic_series"][-5:])
    changed = factor.copy()
    changed.iloc[40, 0] = np.nan
    assert evaluate(changed, prices, config())["fill_count"] == 1
    assert np.isnan(changed.iloc[40, 0])


def test_barra_known_contribution():
    index = pd.date_range("2024-01-01", periods=2, tz="UTC")
    weights = pd.DataFrame({"A": [.5, .5], "B": [.5, .5]}, index=index)
    exposure = pd.DataFrame({"A": [1., 1.], "B": [2., 2.]}, index=index)
    returns = pd.DataFrame({"market": [.02, .04]}, index=index)
    report = barra_attribution(weights, {"market": exposure}, returns, pd.Series([.04, .07], index=index), {"name": "provided-model", "version": "1"})
    assert report["contributions"]["market"][0]["value"] == .03
    assert report["residual"][0]["value"] == pytest.approx(.01)


def test_financing_and_funding_exact():
    dates = pd.date_range("2023-12-31", periods=5, tz="UTC")
    prices = pd.DataFrame({"A": 100., "B": 100.}, index=dates)
    factor = pd.DataFrame({"A": 1., "B": -1.}, index=dates)
    cfg = replace(config(cost_mode="net", financing_annual=.252, funding_daily=.001, position_mode="long_only"), test_end="2024-01-04")
    result = backtest(factor, prices, cfg)
    assert result["pnl"][-1]["value"] == pytest.approx(-60_000)


def test_time_series_quantile_training_only():
    dates = pd.date_range("2023-12-01", periods=60, tz="UTC")
    prices = pd.DataFrame({"A": np.arange(100.,160.), "B": np.arange(200.,260.)}, index=dates)
    factor = prices.copy()
    first = evaluate(factor, prices, config(mode="time_series"))
    changed = factor.copy()
    changed.loc[changed.index > pd.Timestamp("2024-01-20", tz="UTC")] *= -1000
    assert first["group_summary"] == evaluate(changed, prices, config(mode="time_series"))["group_summary"]


def test_recovery_from_latest_equal_peak():
    dates = pd.date_range("2024-01-01", periods=3, tz="UTC")
    result = performance(pd.Series([0., -1_000_000., 1_000_000.], index=dates), pd.Series(0., index=dates), [], config())
    assert result["max_dd_recovery"] == 2
def test_drawdown_points_and_legacy_reconstruction():
    from minermaster.evaluation import drawdown_details, restore_drawdown
    index = pd.date_range("2024-01-01", periods=4, tz="UTC")
    cumulative = pd.Series([3., 3., -2., 3.], index=index)
    risk = drawdown_details(cumulative, 10)
    assert risk["drawdown"]["peak"]["timestamp"] == str(index[1])
    assert risk["drawdown"]["trough"]["timestamp"] == str(index[2])
    assert risk["drawdown"]["recovery"]["timestamp"] == str(index[3])
    legacy = {"config": {"capital": 10}, "strategy": {"pnl": [
        {"timestamp": str(index[0]), "value": -1},
        {"timestamp": str(index[1]), "value": -2},
    ]}}
    data = restore_drawdown(legacy)["strategy"]["drawdown"]
    assert data["status"] == "unrecovered" and data["peak"]["initial"] and data["recovery"] is None
    assert drawdown_details(pd.Series([0., 1.], index=index[:2]), 10)["drawdown"]["status"] == "none"
    assert restore_drawdown({"config": {}, "strategy": {}})["strategy"]["drawdown"]["status"] == "unavailable"


def test_group_nav_whole_costs_and_missing_exit():
    from minermaster.evaluation import group_net_value
    from minermaster.resources import Budget, Meter
    dates = pd.date_range("2024-01-01", periods=7, tz="UTC")
    prices = pd.DataFrame({"A": [10, 10, 10, 10, 12, np.nan, 13], "B": [10] * 7}, index=dates)
    factor = pd.DataFrame({"A": [0] * 7, "B": [1] * 7}, index=dates)
    cfg = replace(config(groups=2, commission_bps=10, cost_mode="net", holding_period=2, rebalance_interval=8),
                  train_end=str(dates[2]), test_start=str(dates[3]), test_end=str(dates[-1]))
    curves, metrics = group_net_value(factor, prices, cfg, Meter(Budget(memory_mb=2048)), with_metrics=True)
    assert [point["value"] for point in curves["1"]] == pytest.approx([1, .999, 1.199, 1.199, 1.2977])
    assert curves["2"][-1]["value"] == pytest.approx(.998)
    assert metrics["1"]["turnover"] == pytest.approx((1 + 1.3) / 4)
    assert metrics["1"]["max_dd"] == pytest.approx(.001)


def test_group_nav_staggered_and_training_boundaries():
    from minermaster.evaluation import group_net_value, quantile_membership
    from minermaster.resources import Budget, Meter
    dates = pd.date_range("2024-01-01", periods=13, tz="UTC")
    prices = pd.DataFrame({"A": np.arange(10., 23.), "B": np.arange(10., 23.)}, index=dates)
    factor = pd.DataFrame({"A": [0.] * 13, "B": [1.] * 13}, index=dates)
    cfg = replace(config(groups=2, schedule="staggered", holding_period=5, rebalance_interval=1),
                  train_end=str(dates[3]), test_start=str(dates[4]), test_end=str(dates[-1]))
    curves = group_net_value(factor, prices, cfg, Meter(Budget(memory_mb=2048)))
    assert curves["1"] == curves["2"]
    # The first daily sleeve contributes one fifth of a one-bar return.
    assert curves["1"][2]["value"] == pytest.approx(1 + .2 / 14)
    ts_cfg = replace(cfg, mode="time_series")
    factor.loc[dates[:4], "A"] = [0, 1, 2, 3]
    factor.loc[dates[4]:, "A"] = 2.
    assert (quantile_membership(factor, factor.loc[dates[4]:], ts_cfg)["A"] == 2).all()
