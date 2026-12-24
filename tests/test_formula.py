import numpy as np
import pandas as pd
import pytest
from minermaster.formula import Runtime, operator_catalog
from minermaster.store import Workspace


def test_dimensions_and_windows():
    x = pd.DataFrame({"A": [1., 2., 3.], "B": [6., 5., 4.]})
    runtime = Runtime()
    assert runtime.compute("cs_rank(x)", {"x": x}).iloc[0].tolist() == [.5, 1.]
    assert runtime.compute("ts_mean(x,2)", {"x": x}).iloc[1].tolist() == [1.5, 5.5]
    assert runtime.compute("ts_rank(x,2)", {"x": x}).iloc[1].tolist() == [1., .5]
    assert runtime.parse("x + 1", {"x"}).id == runtime.parse("x+1", {"x"}).id


@pytest.mark.parametrize("expr", ["__import__('os')", "x.__class__", "x[0]", "ts_lag(x,-1)", "ts_mean(x,0)", "missing(x)"])
def test_reject_unsafe_or_future(expr):
    with pytest.raises((ValueError, KeyError)):
        Runtime().parse(expr, {"x"})


def test_operator_versions(tmp_path):
    runtime = Runtime(Workspace(tmp_path))
    runtime.register("smooth", "ts_mean(x,2)", version="1", publish=True)
    runtime.register("smooth", "ts_mean(x,3)", version="2", publish=True)
    x = pd.DataFrame({"A": [1., 2., 6.]})
    assert runtime.compute("smooth(x)", {"x": x}, {"smooth": "1"}).iloc[-1, 0] == 4
    assert runtime.compute("smooth(x)", {"x": x}, {"smooth": "2"}).iloc[-1, 0] == 3
    runtime.register("unverified", "x+1")
    with pytest.raises(ValueError):
        runtime.parse("unverified(x)", {"x"})


def test_composite_window_and_conditions():
    x = pd.DataFrame({"A": [1., 2., 3.], "B": [6., 5., 4.]})
    runtime = Runtime()
    expression = "where(gt(x,2),clip(ts_decay_linear(ts_sum(x,2),2),-1,10),0)"
    assert runtime.history(expression) == 2
    assert runtime.compute(expression, {"x": x}).iloc[-1].tolist() == pytest.approx([13 / 3, 29 / 3])
    assert runtime.compute("cs_demean(ts_min(x,2))", {"x": x}).iloc[-1].tolist() == [-1., 1.]
    for expr in ("clip(x,2,1)", "where(x,1,0)", "gt(x,0)", "ts_max(x,0)"):
        with pytest.raises(ValueError):
            runtime.parse(expr, {"x"})


def test_operator_catalog_counts_transitive_use(tmp_path):
    store = Workspace(tmp_path)
    runtime = Runtime(store)
    runtime.register("smooth", "ts_sum(x,2)", publish=True)
    runtime.register("smooth", "ts_max(x,3)", version="2", publish=True)
    runtime.register("wrapped", "smooth(x)", publish=True)
    store.put("factor", {"id": "f", "expression": "wrapped(x)+smooth(x)", "status": "active",
                         "operator_versions": {"wrapped": "1", "smooth": "1"}})
    records = {row["id"]: row for row in operator_catalog(store, store.list("operator"))}
    assert records["wrapped@1"]["history"] == 1
    assert records["smooth@1"]["factors"] == records["ts_sum@1"]["factors"] == records["add@1"]["factors"]
    assert len(records["ts_sum@1"]["factors"]) == 1
    assert not records["smooth@2"]["factors"]
def test_quantile_finite_window_ema_and_regression():
    frame = pd.DataFrame({"x": [1., 2., 8., 9.]})
    runtime = Runtime()
    for expr, result in [("ts_quantile(x,.5,3)", 2), ("ts_ema(x,3,3)", 4.75),
                         ("ts_reg_slope(x,3)", 3.5)]:
        values = runtime.compute(expr, {"x": frame})
        assert pd.isna(values.iloc[0, 0])
        assert values.iloc[2, 0] == pytest.approx(result)
        assert runtime.history(expr) == 2
    for expr in ("ts_quantile(x,1.2,3)", "ts_ema(x,4,3)", "ts_reg_slope(x,1)"):
        with pytest.raises(ValueError):
            runtime.parse(expr, {"x"})
def test_reviewed_primitive_window_and_history(tmp_path):
    from minermaster.store import Workspace

    store = Workspace(tmp_path)
    runtime = Runtime(store)
    record = runtime.primitive("mad", "rolling_mad", "1", max_window=5)
    store.put("operator", record)
    data = pd.DataFrame({"A": [1., 4., 2., 3.]})
    assert runtime.compute("mad(close, 3)", {"close": data}).iloc[2, 0] == 1
    assert runtime.history("mad(close, 3)") == 2
    for expression in ("mad(close,-1)", "mad(close,6)", "mad(close,2.5)"):
        with pytest.raises(ValueError, match="窗口"):
            runtime.parse(expression, {"close"})
    with pytest.raises(ValueError, match="别名"):
        runtime.primitive("alias", "rolling_mad", "1")
    with pytest.raises(ValueError, match="不支持"):
        runtime.primitive("unknown", "arbitrary", "1")
    from minermaster.primitives import compute_primitive
    with pytest.raises(ValueError, match="样本预算"):
        compute_primitive("rolling_mad", pd.DataFrame(np.zeros((100_000, 2))), 512, 512)

def test_formula_display_preserves_protected_arithmetic_and_versions():
    from minermaster.formula_display import describe_formula

    runtime = Runtime()
    expression = ("mul(mul(div(sub(highestPrice, lowestPrice), openPrice), "
                  "div(sub(close, openPrice), sub(highestPrice, lowestPrice))), cs_rank(turnoverRate))")
    fields = {name: pd.DataFrame([[value, value]]) for name, value in
              dict(highestPrice=10, lowestPrice=10, openPrice=9, close=10, turnoverRate=1).items()}
    display = describe_formula(runtime, expression, fields, {})
    assert display["math"].count("D(") == 2
    assert "(highestPrice − lowestPrice)" in display["math"]
    assert "Rank截面" in display["math"]
    assert any("并列取平均" in item["description"] for item in display["operators"])
    assert (runtime.compute(expression, fields) == 0).all().all()
    assert describe_formula(runtime, "(close + openPrice) * lowestPrice", fields, {})["math"] == (
        "F = ((close + openPrice) × lowestPrice)")
    runtime.register("mean3", "ts_mean(x, 3)", version="2", publish=True)
    assert describe_formula(runtime, "cs_rank(mean3(close))", fields, {"mean3": "2"})["history_bars"] == 2
    assert describe_formula(runtime, "mean3(close)", fields, {"mean3": "1"})["status"] == "unavailable"
    assert "3 bar" in describe_formula(runtime, "ts_rank(close, 3)", fields, {})["math"]

def test_rolling_runs_and_drawdown_primitives():
    from minermaster.primitives import compute_primitive

    runtime = Runtime()
    run = {"direction": "up", "statistic": "longest"}
    current = {"statistic": "current"}
    maximum = {"statistic": "maximum"}
    panel = pd.DataFrame({"A": [4., 2., 3., 5., 4., 6.],
                          "B": [4., np.nan, 3., 5., 4., 0.]})
    runtime.operators["run@2"] = runtime.primitive("run", "rolling_run_length", "2", rule=run)
    runtime.operators["draw@2"] = runtime.primitive("draw", "rolling_drawdown", "2", rule=maximum)
    versions = {"run": "2", "draw": "2"}
    assert runtime.history("draw(run(close, 4), 3)", versions) == 5
    observed = runtime.compute("run(close, 4)", {"close": panel}, versions)
    assert observed.loc[3, "A"] == 2 and np.isnan(observed.loc[3, "B"])
    result = runtime.compute("draw(close, 4)", {"close": panel}, versions)
    assert result.loc[3, "A"] == .5
    assert compute_primitive("rolling_drawdown", panel, 4, 10, current).loc[3, "A"] == 0
    assert np.isnan(result.loc[5, "B"])
    changed = panel.copy()
    changed.iloc[-1] = 30
    pd.testing.assert_frame_equal(result.iloc[:-1],
                                  runtime.compute("draw(close, 4)", {"close": changed}, versions).iloc[:-1])
    with pytest.raises(ValueError, match="窗口"):
        runtime.parse("run(close, 1)", {"close"}, versions)
    with pytest.raises(ValueError, match="预算"):
        compute_primitive("rolling_run_length", pd.DataFrame(np.zeros((100_000, 2))), 300, 512, run)

def test_public_operator_semantics():
    import numpy as np
    import pandas as pd
    import pytest

    engine = Runtime()
    x = pd.DataFrame({"x": [-2., 2., 2., 4., np.nan]})
    y = pd.DataFrame({"x": [1., 2., 3., 4., 5.]})
    expressions = {
        "ln(x)": (0, np.nan), "pow(x,.5)": (0, np.nan),
        "maximum(x,y)": (0, 1), "minimum(x,y)": (0, -2),
        "ts_cov(x,y,2)": (1, 2), "ts_argmax(x,2)": (2, 1),
        "ts_max_age(x,2)": (2, 0), "ts_product(x,2)": (1, -4),
        "ts_reg_r2(y,3)": (3, 1), "ts_trend_resid(y,3)": (3, 0),
        "ts_beta(y,x,2)": (2, np.nan), "ts_reg_resid(y,x,2)": (1, 0),
        "ts_count(lt(x,0),2)": (1, 1),
        "ts_sum_if(x,logical_and(gt(x,0),lt(y,3)),2)": (1, 2),
        "ts_count(gt(x,0),2)": (4, np.nan), "mask(x,gt(y,2))": (0, np.nan),
        "cs_scale(x,2)": (0, -2), "ts_wma(x,.5,2)": (1, 2 / 3),
        "ts_sma_window(x,1,2,2)": (1, 0),
    }
    for expr, (row, expected) in expressions.items():
        result = engine.compute(expr, {"x": x, "y": y}).iloc[row, 0]
        assert (pd.isna(result) if pd.isna(expected) else result == pytest.approx(expected)), expr
    expression = "ts_sma_window(y,2,5,3)"
    assert engine.history(expression) == 2
    pd.testing.assert_series_equal(engine.compute(expression, {"y": y}).iloc[3:, 0],
                                  engine.compute(expression, {"y": y.iloc[1:]}).iloc[2:, 0])


def test_group_operators_validate_columns_and_retain_missing():
    import pandas as pd
    import pytest

    signal = pd.DataFrame([[2., 2., 3., 4., 5., 9.]])
    groups = pd.DataFrame([["A", "A", "B", "B", None, "C"]])
    groups.attrs["classification"] = True
    engine = Runtime()
    fields = {"x": signal, "group": groups}
    assert engine.compute("cs_group_rank(x,group)", fields).iloc[0, :4].tolist() == [.75, .75, .5, 1.]
    result = engine.compute("cs_group_demean(x,group)", fields)
    assert result.iloc[0, :4].tolist() == [0, 0, -.5, .5]
    assert result.iloc[0, 4:].isna().all()
    for expression in ["add(x,group)", "cs_group_rank(x,x)", "cs_group_rank(x,1)"]:
        with pytest.raises(ValueError, match="分类"):
            engine.compute(expression, fields)


def test_recursive_sma_checkpoint_matches_full_history():
    import numpy as np
    import pandas as pd
    from minermaster.alpha_operators import sma_block

    values = np.array([[2., np.nan], [6., 9.], [np.nan, 5.], [10., 0.]])
    first, state = sma_block(values[:2], .5)
    last, _ = sma_block(values[2:], .5, state)
    frame = pd.DataFrame(values)
    runtime = Runtime()
    np.testing.assert_allclose(runtime.compute("ts_sma(x,1,2)", {"x": frame}), np.vstack([first, last]))
    np.testing.assert_allclose(last, [[np.nan, 7.], [7., 3.5]])
    assert runtime.stateful("add(ts_sma(x,1,2),1)", {})
