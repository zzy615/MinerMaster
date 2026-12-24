"""Report-only portfolio simulations, keyed by the original evaluation."""
from dataclasses import replace

from .evaluation import EvaluationConfig, backtest, clean_signal, group_net_value
from .holdout import replay_factor


def group_report_input(store, factor_id, holdout_id, *, version=2):
    factor = store.get("factor", factor_id)
    report = factor["report"]
    if holdout_id:
        saved = store.get("holdout_report", holdout_id)
        if saved["factor_id"] != factor_id:
            raise ValueError("保留报告与所选因子不匹配")
        report = saved["report"]
    key = store.cache_key({"kind": f"group_net_value_v{version}", "factor_id": factor_id, "holdout_id": holdout_id,
                           "formula": factor["formula_id"], "versions": factor["operator_versions"],
                           "dataset": factor["dataset_id"], "version": factor.get("dataset_version"),
                           "input": factor.get("source_plan"), "config": report["config"]})
    return key, factor, report


def replay_report(store, factor, report, holdout_id, meter):
    if not store.find("dataset", factor["dataset_id"]):
        raise ValueError("原始数据集版本已不可用，无法补算组合表现")
    config = EvaluationConfig(**report["config"])
    aligned = report.get("label_version") == 2
    if aligned:
        from .research_run import replay_frozen
        frozen = store.get("frozen_research", factor["freeze_id"])
        phase = "holdout" if holdout_id and report["purpose"] == "report_only" else "test" if holdout_id else "validation"
        if not holdout_id and report["purpose"] == "training":
            phase = "training"
        plan, value, _, execution, config = replay_frozen(store, frozen, phase, meter)
    else:
        plan, value, _, execution = replay_factor(store, factor, config, meter)
    return plan, value, execution, config, aligned


def compute_group_report(store, factor_id, holdout_id, meter):
    key, factor, report = group_report_input(store, factor_id, holdout_id)
    cached = store.find("group_report", key)
    if cached:
        return cached
    plan, value, execution, config, aligned = replay_report(store, factor, report, holdout_id, meter)
    curves, metrics = group_net_value(value, execution, config, meter, aligned=aligned, with_metrics=True)
    meter.check()
    return store.put("group_report", {"id": key, "factor_id": factor_id, "holdout_id": holdout_id,
                                      "purpose": report["purpose"], "cost_mode": config.cost_mode,
                                      "input_plan": plan, "curves": curves, "metrics": metrics,
                                      "start": config.test_start, "end": config.test_end})


def compute_portfolio_comparison(store, factor_id, holdout_id, meter):
    key, factor, report = group_report_input(store, factor_id, holdout_id)
    cached = store.find("portfolio_comparison", key)
    if cached:
        return cached
    _, value, execution, config, aligned = replay_report(store, factor, report, holdout_id, meter)
    alternate = "long_only" if config.position_mode == "long_short" else "long_short"
    meter.check(value.size * 16)
    signal = clean_signal(value)
    strategy = backtest(signal, execution, replace(config, position_mode=alternate),
                        aligned=aligned, meter=meter, trade_details=False)
    meter.check()
    return store.put("portfolio_comparison", {"id": key, "factor_id": factor_id, "holdout_id": holdout_id,
                                               "position_mode": alternate, "strategy": strategy})
