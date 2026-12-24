"""Reviewed causal kernels used by declarative operator proposals."""
import numpy as np
import pandas as pd


def median_absolute_deviation(values):
    return np.median(np.abs(values - np.median(values)))


def maximum_age(values):
    return np.argmax(values[::-1])


KERNELS = {
    "rolling_mad": (median_absolute_deviation, "先计算窗口中位数，再取各值与它的绝对差的中位数。结果越大，窗口内波动越大。", 1.0),
    "rolling_max_age": (maximum_age, "返回窗口中最近一次最大值距当前的 bar 数。当前值等于窗口最大值时返回 0。", 1.0),
}
TRANSITION = "rolling_transition_rate"
RUN_LENGTH = "rolling_run_length"
DRAWDOWN = "rolling_drawdown"
RULE_KERNELS = {TRANSITION, RUN_LENGTH, DRAWDOWN}
SIGNS = {"up": 1, "flat": 0, "down": -1}


def primitive_spec(kernel, rule):
    if not isinstance(kernel, str) or (kernel not in KERNELS and kernel not in RULE_KERNELS):
        raise ValueError("不支持该基础算子计算语义")
    if kernel in KERNELS and rule in (None, {}):
        return {}
    if kernel == TRANSITION and isinstance(rule, dict) and set(rule) == {"event", "lag", "after"}:
        event, lag, after = rule["event"], rule["lag"], rule["after"]
        if (isinstance(event, str) and event in SIGNS and isinstance(after, str)
                and after in ("any", *SIGNS) and type(lag) is int and 1 <= lag <= 8):
            return {"event": event, "lag": lag, "after": after}
    if kernel == RUN_LENGTH and isinstance(rule, dict) and set(rule) == {"direction", "statistic"}:
        if rule["direction"] in tuple(SIGNS) and rule["statistic"] in ("longest", "trailing"):
            return dict(rule)
    if kernel == DRAWDOWN and isinstance(rule, dict) and set(rule) == {"statistic"}:
        if rule["statistic"] in ("maximum", "current"):
            return dict(rule)
    raise ValueError("基础算子规则无效")


def primitive_description(kernel, rule):
    directions = {"up": "上涨", "down": "下跌", "flat": "持平"}
    if kernel == TRANSITION:
        movement = f"逐根比较相距 {rule['lag']} bar 的前后值"
        event = directions[rule["event"]]
        if rule["after"] == "any":
            return f"在窗口内，{movement}，返回变动为{event}的次数占比。"
        after = directions[rule["after"]]
        return f"在窗口内，{movement}。只统计前一段为{after}的样本，返回下一段为{event}的比例。无符合条件的样本时结果缺失。"
    if kernel == RUN_LENGTH:
        direction = directions[rule["direction"]]
        segment = "窗口内最长一段" if rule["statistic"] == "longest" else "窗口末尾紧邻当前值的一段"
        return f"返回{segment}连续{direction}的长度，按相邻两根 bar 之间的变化次数计。"
    if kernel == DRAWDOWN:
        statistic = "窗口内任一点相对截至该点峰值的最大跌幅" if rule["statistic"] == "maximum" else "当前值相对窗口最高值的跌幅"
        return f"返回{statistic}，以正比例表示。窗口含零或负值时结果缺失。"
    return KERNELS[kernel][1]


def primitive_name(kernel, rule):
    if kernel == TRANSITION:
        return f"tr_{rule['after']}_{rule['event']}_{rule['lag']}"
    if kernel == RUN_LENGTH:
        length = "max" if rule["statistic"] == "longest" else "tail"
        return f"run_{rule['direction']}_{length}"
    if kernel == DRAWDOWN:
        return "dd_max" if rule["statistic"] == "maximum" else "dd_now"
    return {"rolling_mad": "mad", "rolling_max_age": "max_age"}[kernel]


def primitive_signature(record):
    rule = record.get("rule") or {}
    return record.get("kernel"), tuple(sorted(rule.items()))


def minimum_window(rule):
    if rule and "lag" in rule:
        return 1 + rule["lag"] * (1 if rule["after"] == "any" else 2)
    return 2 if rule else 1


def check_window(window, ceiling, minimum=1):
    if type(window) is not int or not minimum <= window <= ceiling:
        raise ValueError(f"基础算子窗口必须是 {minimum} 至 {ceiling} 的整数")


def compute_primitive(kernel, panel, window, ceiling, rule=None):
    check_window(window, ceiling, minimum_window(rule))
    if not isinstance(panel, pd.DataFrame):
        raise ValueError("基础算子需要数值面板")
    if kernel == TRANSITION:
        return transition_rate(panel, window, rule)
    if panel.size * window > 50_000_000:
        raise ValueError("基础算子滚动计算超过样本预算")
    if kernel == RUN_LENGTH:
        def run_length(values):
            matches = np.sign(np.diff(values)) == SIGNS[rule["direction"]]
            ends = np.flatnonzero(~matches)
            if rule["statistic"] == "trailing":
                return len(matches) - (int(ends[-1]) + 1 if ends.size else 0)
            return np.diff(np.r_[-1, ends, len(matches)]).max() - 1
        return panel.rolling(window, min_periods=window).apply(run_length, raw=True)
    if kernel == DRAWDOWN:
        def drawdown(values):
            if (values <= 0).any():
                return np.nan
            losses = 1 - values / np.maximum.accumulate(values)
            return losses.max() if rule["statistic"] == "maximum" else losses[-1]
        return panel.rolling(window, min_periods=window).apply(drawdown, raw=True)
    return panel.rolling(window, min_periods=window).apply(KERNELS[kernel][0], raw=True)


def transition_rate(panel, window, rule):
    lag = rule["lag"]
    observations = window - minimum_window(rule) + 1
    result = np.empty(panel.shape)
    block_width = max(1, 262_144 // max(1, len(panel)))
    for start in range(0, panel.shape[1], block_width):
        cols = slice(start, start + block_width)
        values = panel.iloc[:, cols].astype(float)
        previous = values.shift(lag)
        move = (values > previous).astype(np.int8) - (values < previous).astype(np.int8)
        hit = move == SIGNS[rule["event"]]
        if rule["after"] == "any":
            rate = hit.rolling(observations).mean()
        else:
            eligible = move.shift(lag) == SIGNS[rule["after"]]
            count = eligible.rolling(observations).sum()
            rate = (hit & eligible).rolling(observations).sum() / count.where(count > 0)
        complete = np.isfinite(values).rolling(window).sum() == window
        result[:, cols] = rate.where(complete).to_numpy()
    return pd.DataFrame(result, index=panel.index, columns=panel.columns)


def validate_primitive(kernel, ceiling, rule=None):
    rule = primitive_spec(kernel, rule)
    window = max(3, minimum_window(rule))
    check_window(ceiling, 512, window)
    if kernel == TRANSITION:
        lag = rule["lag"]
        before = SIGNS[rule["after"]] if rule["after"] != "any" else 0
        event = SIGNS[rule["event"]]
        values = np.zeros(window + 1)
        values[window - 1 - lag] = before
        values[window - 1] = before + event
        sample = pd.DataFrame({"A": values, "B": np.where(np.arange(len(values)) == 1, np.nan, values)})
        changed = sample.copy()
        changed.iloc[-1] = 99.
        output = compute_primitive(kernel, sample, window, ceiling, rule)
        comparison = compute_primitive(kernel, changed, window, ceiling, rule)
        if (output.shape != sample.shape or not 0 < output.iloc[window - 1, 0] <= 1
                or not output.iloc[:window - 1].isna().all().all() or not output["B"].isna().all()
                or not output.iloc[:-1].equals(comparison.iloc[:-1])):
            raise ValueError("基础算子合成样本或因果性验证失败")
        return rule
    sample = pd.DataFrame({"A": [1., 4., 2., 3.], "B": [1., np.nan, 3., 2.]})
    check_sample = {
        "rolling_mad": 1.0, "rolling_max_age": 1.0,
        DRAWDOWN: .5, RUN_LENGTH: 0,
    }
    expected = check_sample[kernel]
    if kernel == RUN_LENGTH and rule["direction"] != "flat":
        expected = int(rule["statistic"] == "longest" or rule["direction"] == "down")
    output = compute_primitive(kernel, sample, 3, ceiling, rule)
    changed = sample.copy()
    changed.iloc[-1] = 99.
    comparison = compute_primitive(kernel, changed, 3, ceiling, rule)
    if (output.shape != sample.shape or output.iloc[2, 0] != expected
            or not output.iloc[:2].isna().all().all() or not output["B"].isna().all()
            or not output.iloc[:-1].equals(comparison.iloc[:-1])):
        raise ValueError("基础算子合成样本或因果性验证失败")
    return rule
