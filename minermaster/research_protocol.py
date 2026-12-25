"""Versioned research phases and comparable horizon statistics."""
from dataclasses import dataclass, replace

import numpy as np
import pandas as pd

from .evaluation import EvaluationConfig, clean_signal, finite, forward_labels, ic_report, series_records, utc


@dataclass(frozen=True)
class ResearchProtocol:
    version: int = 2
    horizons: tuple = (1, 3, 5, 10, 20)
    training_horizon: int | None = None
    fixed_horizon: int | None = None
    fixed_direction: int | None = None
    holding_period: int | None = None
    tune_parameters: bool = False

    selection_version: int = 0

    def __post_init__(self):
        if type(self.selection_version) is not int or self.selection_version not in (0, 1):
            raise ValueError("未知选期版本")
        if self.selection_version:
            if (self.version != 5 or not isinstance(self.horizons,(list,tuple)) or not self.horizons or self.training_horizon is not None
                    or any(type(h) is not int or not 1 <= h <= 252 for h in self.horizons)):
                raise ValueError("训练选期需要两段协议和 1–252 范围，不可指定初筛单期")
            object.__setattr__(self, "horizons", tuple(range(min(self.horizons), max(self.horizons)+1)))

    def validate(self, config, start):
        if self.version not in (2, 3, 4, 5):
            raise ValueError("未知研究协议版本")
        if self.version == 5 and (config.validation_start or config.validation_end):
            raise ValueError("两段协议不接受验证日期，请清空或选择三段协议")
        if self.version == 5 and not start:
            raise ValueError("请指定训练起点")
        if self.version < 5 and (not start or not (config.validation_start and config.validation_end)):
            raise ValueError("新任务必须指定训练起点、验证起止和测试起止")
        if not utc(start) < utc(config.train_end):
            raise ValueError("训练起点必须早于训练截止")
        if self.version < 4 and (config.report_start or config.report_end):
            raise ValueError("新版独立测试使用 test_start 和 test_end")
        if (not isinstance(self.horizons, (tuple, list)) or not self.horizons or
                any(type(h) is not int or h < 1 for h in self.horizons) or
                len(set(self.horizons)) != len(self.horizons)):
            raise ValueError("候选周期须为不重复的正整数 bar 列表")
        for horizon in (self.training_horizon, self.fixed_horizon):
            if horizon is not None and (type(horizon) is not int or horizon not in self.horizons):
                raise ValueError("训练或固定预测周期必须在候选周期中")
        if self.fixed_direction is not None and (type(self.fixed_direction) is not int or self.fixed_direction not in (-1, 1)):
            raise ValueError("固定方向须为 -1 或 1")
        if self.holding_period is not None and (type(self.holding_period) is not int or self.holding_period < 1):
            raise ValueError("持有周期须为正整数")
        if self.version >= 3 and self.holding_period is not None:
            raise ValueError("持有周期随最终预测周期设置")
        if type(self.tune_parameters) is not bool:
            raise ValueError("参数调优须为布尔值")
        allowed = [h for h in self.horizons if self.compatible(config, h)]
        if not allowed or (self.fixed_horizon is not None and self.fixed_horizon not in allowed):
            raise ValueError("预测周期与持有期或错峰调仓间隔不兼容")
        return self

    def compatible(self, config, horizon):
        if self.version >= 3:
            return True
        holding = self.holding_period or horizon
        return config.schedule != "staggered" or holding % config.rebalance_interval == 0

    def execution(self, config, horizon):
        if self.version >= 3:
            return replace(config, horizon=horizon, holding_period=horizon,
                           rebalance_interval=1 if config.schedule == "staggered" else horizon)
        return replace(config, horizon=horizon, holding_period=self.holding_period or horizon)

    @property
    def training(self):
        if self.selection_version:
            return self.fixed_horizon or min(self.horizons)
        return self.training_horizon or (5 if 5 in self.horizons else min(self.horizons))

    @property
    def training_horizons(self):
        if self.selection_version and self.fixed_horizon:
            return (self.fixed_horizon,)
        return (self.training_horizon,) if self.training_horizon is not None else tuple(sorted(self.horizons))


def research_config(job):
    defaults = {} if job.get("rerun_of") else dict(cost_mode="net", commission_bps=5, slippage_bps=3)
    config = EvaluationConfig(**{**defaults, **job["evaluation"]})
    if config.training_sample:
        raise ValueError("任务不能自行指定内部训练评估状态")
    if job.get("research") is None:
        return config.validate(), None
    protocol = ResearchProtocol(**job["research"])
    if protocol.version >= 3:
        protocol.validate(config, job.get("input_start"))
        return protocol.execution(config, protocol.training).validate(), protocol
    # The holding period is resolved after validation. A provisional value is
    # used only to run the shared execution configuration checks.
    if config.schedule == "staggered" and protocol.holding_period is None and type(config.rebalance_interval) is int:
        config = replace(config, holding_period=config.rebalance_interval)
    elif protocol.holding_period is not None:
        config = replace(config, holding_period=protocol.holding_period)
    return config.validate(), protocol.validate(config, job.get("input_start"))


def selection_config(config, task):
    if task["research"].get("version", 2) == 5:
        return replace(config, test_start=task["input_start"], test_end=config.train_end,
                       report_start="", report_end="", training_sample=True)
    return phase_config(config, "validation")


def phase_config(config, phase, *, horizon=None, holding=None, direction=None):
    ranges = {"validation": (config.validation_start, config.validation_end),
              "test": (config.test_start, config.test_end), "holdout": (config.report_start, config.report_end)}
    if phase not in ranges or not all(ranges[phase]):
        raise ValueError("报告阶段无效")
    start, end = ranges[phase]
    return replace(config, test_start=start, test_end=end, validation_start="", validation_end="",
                   report_start="", report_end="",
                   horizon=horizon or config.horizon, holding_period=holding or config.holding_period,
                   direction=direction or config.direction)


def horizon_statistics(factor, prices, config, protocol, meter=None, *, selected_report=None):
    mask = (prices.index >= utc(config.test_start)) & (prices.index <= utc(config.test_end))
    signal = clean_signal(factor.reindex_like(prices)).loc[mask]
    summary, series = {}, {}
    for h in sorted(protocol.horizons):
        if meter:
            meter.check(prices.size * 8 * 6)
        target, excluded = forward_labels(prices, h, delay=config.execution_delay,
                                          start=config.test_start, end=config.test_end)
        pairs = target.loc[mask]
        if signal.attrs.get("preserve_missing"):
            pairs = pairs.where(signal.notna())
        report = selected_report if selected_report is not None and h == config.horizon else ic_report(signal, pairs, config)
        pearson = pd.Series([row["value"] for row in report["ic_series"]], index=signal.index, dtype=float)
        series[h] = pearson
        summary[str(h)] = {"ic": report["ic"], "rank_ic": report["rank_ic"], "valid_periods": int(pearson.count()),
                           "valid_samples": int(pairs.count().sum()), "eligible_periods": int(mask.sum()),
                           "excluded_boundary_bars": excluded, "compatible": protocol.compatible(config, h),
                           "ic_series": report["ic_series"], "cumulative_ic": series_records(pearson.cumsum())}
    comparable = [s for h, s in series.items() if summary[str(h)]["compatible"] and s.count() >= config.min_samples]
    common = pd.concat(comparable, axis=1).notna().all(axis=1) if comparable else pd.Series(False, index=signal.index)
    for h, pearson in series.items():
        shared = pearson.where(common)
        summary[str(h)]["common_ic"] = finite(shared.mean()) if shared.count() >= config.min_samples else None
        summary[str(h)]["common_cumulative_ic"] = series_records(shared.cumsum())
    return {"periods": summary, "common_periods": int(common.sum())}


def choose_configuration(config, protocol, statistics):
    periods = statistics["periods"]
    if protocol.fixed_horizon is None:
        values = [(abs(row["common_ic"]), -int(h)) for h, row in periods.items()
                  if row["compatible"] and row["common_ic"] is not None]
        if not values:
            raise ValueError("择参区间共同有效 IC 时点不足，请调整范围或指定固定周期")
        horizon = -max(values)[1]
    else:
        horizon = protocol.fixed_horizon
    selected = periods[str(horizon)]
    ic = selected["common_ic"] if protocol.fixed_horizon is None else selected["ic"]
    if ic is None or selected["valid_periods"] < config.min_samples:
        raise ValueError("主周期有效 IC 时点不足")
    direction = protocol.fixed_direction or (-1 if ic < 0 else 1 if ic > 0 else config.direction)
    return replace(protocol.execution(config, horizon), direction=direction).validate()
