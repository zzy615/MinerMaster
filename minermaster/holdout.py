"""Evaluation of an explicitly held-out range, isolated from factor admission."""
from dataclasses import asdict, replace

from .evaluation import EvaluationConfig, evaluate, utc
from .financial_evidence import strict_fields
from .formula import Runtime
from .research_input import prepare, research_panels


def holdout_report(store, ident, meter, *, purpose=None):
    record = store.get("factor", ident)
    if record.get("freeze_id"):
        from .research_run import independent_report
        return independent_report(store, ident, meter, purpose=purpose)
    cfg = EvaluationConfig(**record["report"]["config"])
    if not cfg.report_start or not cfg.report_end:
        raise ValueError("任务未配置独立保留区间")
    config = replace(cfg, test_start=cfg.report_start, test_end=cfg.report_end, report_start="", report_end="")
    plan, value, prices, execution = replay_factor(store, record, config, meter)
    report = evaluate(value, prices, config, execution)
    report["purpose"] = "report_only"
    meter.check()
    return store.put("holdout_report", {"factor_id": ident, "report": report, "input_plan": plan})


def replay_factor(store, record, config, meter):
    task = store.find("task", record["task_id"]) or {
        key: record[key] for key in ("dataset_id", "dataset_version", "fields", "symbols") if key in record
    }
    if "source_plan" in record and not task.get("auxiliary_sources"):
        source = record["source_plan"]
        keys = ("dataset_id", "version", "fields", "time_match", "symbol_map", "max_age_seconds",
                "financial_mode", "industry_mode", "signal_time")
        task = {**task, "input_start": source["start"], "all_symbols": not task.get("symbols"),
                "auxiliary_sources": [{key: entry[key] for key in keys if key in entry}
                                      for entry in source.get("auxiliary_sources", [])]}
    runtime = Runtime(store)
    warmup = runtime.history(record["expression"], record["operator_versions"])
    plan, raw = prepare(store, {**task, "evaluation": asdict(config), "warmup_bars": warmup}, meter=meter)
    selected = list(dict.fromkeys(record["fields"] + [config.reference_price, config.execution_price]))
    strict = strict_fields(plan)
    fields, execution = research_panels(raw, selected, config, strict)
    from .research_run import formula_values
    definition = runtime.parse(record["expression"], fields, record["operator_versions"],
                               categorical={key for key, frame in fields.items() if frame.attrs.get("classification")})
    prices = fields[config.reference_price]
    value = formula_values(runtime, definition, fields, prices, meter, strict)
    actual = value.index >= utc(task["input_start"]) if task.get("input_start") else slice(None)
    return plan, value.loc[actual], prices.loc[actual], execution.loc[actual]
