"""Causal numeric and categorical primitives from the public alpha inventory."""
import numpy as np
import pandas as pd


OPERATORS = {
    "sign": (("x",), "符号，零返回零"),
    "ln": (("x",), "正数的自然对数，非正值缺失"),
    "pow": (("x", "exponent"), "实数幂，非实数及溢出结果缺失"),
    "maximum": (("x", "y"), "逐元素最大值"),
    "minimum": (("x", "y"), "逐元素最小值"),
    "logical_and": (("left", "right"), "布尔与，缺失条件保留"),
    "logical_or": (("left", "right"), "布尔或，缺失条件保留"),
    "mask": (("x", "condition"), "仅保留满足条件的值，维持原时间轴"),
    "cs_scale": (("x", "scale"), "逐截面缩放至指定绝对值总和，零分母缺失"),
    "cs_group_demean": (("x", "group"), "同日同行业有效值减组内均值，至少两只有效证券"),
    "cs_group_rank": (("x", "group"), "同日同行业升序百分位，并列平均秩，至少两只有效证券"),
    "ts_cov": (("x", "y", "window"), "成对完整窗口样本协方差，自由度为 1"),
    "ts_product": (("x", "window"), "完整窗口累乘"),
    "ts_argmax": (("x", "window"), "最大值位置，从最旧一端按 1 起算，并列取首次"),
    "ts_argmin": (("x", "window"), "最小值位置，从最旧一端按 1 起算，并列取首次"),
    "ts_max_age": (("x", "window"), "最近最大值距当前的 bar 数，当前为 0"),
    "ts_min_age": (("x", "window"), "最近最小值距当前的 bar 数，当前为 0"),
    "ts_reg_r2": (("x", "window"), "对 bar 序号回归的 R²，常量窗口缺失"),
    "ts_trend_resid": (("x", "window"), "对 bar 序号回归的期末残差"),
    "ts_beta": (("y", "x", "window"), "滚动含截距回归斜率，常量自变量缺失"),
    "ts_reg_resid": (("y", "x", "window"), "滚动含截距回归的期末残差"),
    "ts_count": (("condition", "window"), "完整窗口内满足条件的次数"),
    "ts_sum_if": (("x", "condition", "window"), "完整窗口内对满足条件的值求和"),
    "ts_wma": (("x", "decay", "window"), "固定窗口指数加权，最新权重为 1，权重归一化"),
    "ts_sma_window": (("x", "m", "n", "window"), "定长窗口首值初始化，以 m/n 递归平滑"),
    "ts_sma": (("x", "m", "n"), "从任务历史首个有效值开始，以 m/n 递归平滑；缺失当期无输出，保留状态"),
}
BOOLEAN_ARGS = {"logical_and": (0, 1), "logical_or": (0, 1), "mask": (1,), "ts_count": (0,), "ts_sum_if": (1,)}
BOOLEAN_OUTPUT = {"logical_and", "logical_or"}
GROUP_OPERATORS = {"cs_group_demean", "cs_group_rank"}
PAIR_WINDOW = {"ts_cov", "ts_beta", "ts_reg_resid", "ts_reg_r2", "ts_trend_resid"}
STATEFUL = {"ts_sma"}


def elementwise(left, right, operation):
    frames = [item for item in (left, right) if isinstance(item, pd.DataFrame)]
    if len(frames) == 2 and (not left.columns.equals(right.columns) or not left.index.equals(right.index)):
        raise ValueError("算子输入须使用相同标的和时间索引")
    a, b = (item.to_numpy(dtype=float, na_value=np.nan) if isinstance(item, pd.DataFrame) else float(item)
            for item in (left, right))
    with np.errstate(all="ignore"):
        result = np.where(np.isfinite(a) & np.isfinite(b), operation(a, b), np.nan)
    result = np.where(np.isfinite(result), result, np.nan)
    return pd.DataFrame(result, index=frames[0].index, columns=frames[0].columns) if frames else result.item()


def _group(x, groups, rank):
    if not isinstance(x, pd.DataFrame) or not x.index.equals(groups.index) or not x.columns.equals(groups.columns):
        raise ValueError("行业与信号须使用同一面板")
    output = np.full(x.shape, np.nan)
    for row, (values, labels) in enumerate(zip(x.to_numpy(), groups.to_numpy())):
        valid = np.isfinite(values) & pd.notna(labels)
        current = pd.Series(values[valid])
        grouping = current.groupby(labels[valid], sort=False)
        count = grouping.transform("size")
        computed = grouping.rank(method="average").div(count) if rank else current - grouping.transform("mean")
        output[row, valid] = computed.where(count >= 2)
    return pd.DataFrame(output, index=x.index, columns=x.columns)


def sma_block(values, alpha, prior=None):
    state = np.full(values.shape[1], np.nan) if prior is None else prior.copy()
    output = np.full(values.shape, np.nan)
    for row, current in enumerate(values):
        valid = np.isfinite(current)
        known = state[valid]
        observed = current[valid]
        state[valid] = np.where(np.isfinite(known), alpha * observed + (1 - alpha) * known, observed)
        output[row, valid] = state[valid]
    return output, state


def compute_alpha(name, args):
    x = args[0]
    if name == "sign":
        return np.sign(x)
    if name == "ln":
        return elementwise(x, 0, lambda a, _: np.log(a))
    if name in {"pow", "maximum", "minimum", *BOOLEAN_OUTPUT, "mask"}:
        operation = {"pow": np.power, "maximum": np.maximum, "minimum": np.minimum,
                     "logical_and": np.logical_and, "logical_or": np.logical_or,
                     "mask": lambda a, b: np.where(b, a, np.nan)}[name]
        return elementwise(x, args[1], operation)
    if name == "cs_scale":
        clean = x.where(np.isfinite(x))
        return clean.div(clean.abs().sum(axis=1).replace(0, np.nan), axis=0) * args[1]
    if name in GROUP_OPERATORS:
        return _group(x, args[1], name == "cs_group_rank")
    if name in STATEFUL:
        result, _ = sma_block(x.to_numpy(), args[1] / args[2])
        return pd.DataFrame(result, index=x.index, columns=x.columns)
    window = args[-1]
    rolling = x.rolling(window, min_periods=window)
    if name == "ts_cov":
        return rolling.cov(args[1])
    if name == "ts_product":
        return rolling.apply(np.prod, raw=True).replace([np.inf, -np.inf], np.nan)
    if name in {"ts_argmax", "ts_argmin", "ts_max_age", "ts_min_age"}:
        pick = np.argmax if name in {"ts_argmax", "ts_max_age"} else np.argmin
        return rolling.apply(lambda a: pick(a[::-1]) if name.endswith("_age") else pick(a) + 1, raw=True)
    if name in {"ts_reg_r2", "ts_trend_resid"}:
        t = np.arange(len(x), dtype=float)
        time = pd.Series(t, index=x.index)
        if name == "ts_reg_r2":
            return rolling.corr(time).pow(2).clip(upper=1).where(rolling.var().gt(0))
        offset = (window - 1) / 2
        weighted = x.mul(t, axis=0).rolling(window, min_periods=window).sum()
        slope = (weighted - rolling.sum().mul(t - offset, axis=0)) / (window * (window**2 - 1) / 12)
        return x - rolling.mean() - offset * slope
    if name in {"ts_beta", "ts_reg_resid"}:
        y = args[1]
        paired = y.where(x.notna())
        y_rolling = paired.rolling(window, min_periods=window)
        beta = rolling.cov(paired).div(y_rolling.var().replace(0, np.nan))
        return beta if name == "ts_beta" else x - rolling.mean() - beta * (paired - y_rolling.mean())
    if name == "ts_count":
        return rolling.sum()
    if name == "ts_sum_if":
        conditioned = elementwise(x, args[1], lambda a, b: np.where(b, a, 0))
        return conditioned.rolling(window, min_periods=window).sum()
    if name == "ts_wma":
        weights = args[1] ** np.arange(window - 1, -1, -1, dtype=float)
        weights /= weights.sum()
    else:
        alpha = args[1] / args[2]
        weights = alpha * (1 - alpha) ** np.arange(window - 1, -1, -1)
        weights[0] = (1 - alpha) ** (window - 1)
    return rolling.apply(lambda values: values @ weights, raw=True)
