from dataclasses import replace

import numpy as np
import pandas as pd
import pytest

from minermaster.evaluation import EvaluationConfig, forward_labels
from minermaster.research_protocol import ResearchProtocol, choose_configuration, horizon_statistics


def config(**options):
    return replace(EvaluationConfig(train_end="2024-01-10", validation_start="2024-01-11",
                                    validation_end="2024-01-20", test_start="2024-01-21",
                                    test_end="2024-02-05"), **options).validate()


def test_protocol_windows_and_schedule():
    c = config()
    assert ResearchProtocol().validate(c, "2024-01-01").training == 5
    with pytest.raises(ValueError):
        ResearchProtocol().validate(replace(c, validation_start="", validation_end=""), "2024-01-01")
    with pytest.raises(ValueError):
        config(validation_end="2024-01-21")
    with pytest.raises(ValueError):
        ResearchProtocol(horizons=(3,), fixed_horizon=3).validate(config(schedule="staggered"), "2024-01-01")


def test_labels_use_delayed_start_and_bounded_end():
    i = pd.date_range("2024-01-01", periods=12, tz="UTC")
    prices = pd.DataFrame({"x": np.arange(1., 13.), "y": np.arange(1., 13.)}, index=i)
    prices.loc[i[2], "y"] = np.inf
    y, excluded = forward_labels(prices, 5, delay=1, start=i[1], end=i[9])
    assert y.loc[i[1], "x"] == pytest.approx(8 / 3 - 1)
    assert pd.isna(y.loc[i[1], "y"])
    assert pd.isna(y.loc[i[0], "x"])
    assert y.loc[i[4]:].isna().all().all()
    assert excluded == 6


def test_common_dates_sign_tie_and_fixed_setting():
    c = config(test_start="2024-01-23", schedule="staggered", rebalance_interval=2, holding_period=6)
    i = pd.date_range("2024-01-01", periods=36, tz="UTC")
    prices = pd.DataFrame({x: np.power(1 + .01*x, np.arange(len(i))) for x in (1, 2, 3, 4)}, index=i)
    factor = pd.DataFrame({x: -x for x in (1, 2, 3, 4)}, index=i)
    protocol = ResearchProtocol(horizons=(1, 2, 4))
    data = horizon_statistics(factor, prices, c, protocol)
    rows = data["periods"]
    assert rows["1"]["compatible"] is False
    assert rows["4"]["valid_periods"] < rows["2"]["valid_periods"]
    assert rows["4"]["common_cumulative_ic"][-1]["value"] is None
    rows["2"]["common_ic"] = rows["4"]["common_ic"] = -.8
    selected = choose_configuration(c, protocol, data)
    assert (selected.horizon, selected.direction, selected.holding_period) == (2, -1, 2)
    assert choose_configuration(c, replace(protocol, fixed_horizon=4, fixed_direction=1), data).direction == 1


@pytest.mark.parametrize(("schedule", "interval"), [("whole", 3), ("staggered", 1)])
def test_selected_v3_period_defines_execution(schedule, interval):
    c = config(schedule=schedule)
    protocol = ResearchProtocol(version=3, horizons=(3, 5))
    stats = {"periods": {
        "3": {"compatible": True, "common_ic": .8, "valid_periods": 10},
        "5": {"compatible": True, "common_ic": .2, "valid_periods": 10},
    }}
    selected = choose_configuration(c, protocol, stats)
    assert (selected.horizon, selected.holding_period, selected.rebalance_interval) == (3, 3, interval)
