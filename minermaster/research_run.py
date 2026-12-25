"""Post-search validation and read-only replay of the frozen research protocol."""
from dataclasses import asdict, replace
import ast
import os
import time

import numpy as np
import pandas as pd

from .evaluation import EvaluationConfig, clean_signal, evaluate, finite, forward_labels, ic_decay, row_correlations, utc
from .financial_evidence import strict_fields
from .formula import Runtime
from .fundamental import classify, direction_protocol
from .fundamental_report import comparison, save_trace
from .industry import categorical_fields
from .library import FactorLibrary
from .research_input import prepare, research_panels, RESEARCH_SCAN_BYTES
from .research_protocol import ResearchProtocol, choose_configuration, horizon_statistics, phase_config, selection_config
from .resources import Budget, BudgetExceeded, Meter


def source_lineage(store, job, db=None):
    identifiers = set()
    pending = [job["dataset_id"], *(source["dataset_id"] for source in job.get("auxiliary_sources", []))]
    visited = set()
    while pending:
        ident = pending.pop()
        if ident in visited:
            continue
        visited.add(ident)
        record = store.get("dataset", ident, db)
        identifiers.add("dataset:" + record.get("dataset_id", ident))
        identifiers.update("source:" + os.path.normcase(source["path"]) for source in record.get("source_files", []))
        pending.extend(source["id"] for source in (record.get("parent") or {}).get("sources", []) if source.get("id"))
    return sorted(identifiers)


def stage_panels(store, task, phase, meter, *, freeze_id=None, replay_fields=None, replay_history=0,
                 validation_fields=None):
    config = EvaluationConfig(**task["evaluation"])
    plan, raw = prepare(store, task, phase=phase, meter=meter, freeze_id=freeze_id,
                        replay_fields=replay_fields, replay_history=replay_history, validation_fields=validation_fields)
    before_panel = time.monotonic()
    selected = (validation_fields if validation_fields is not None else
                task["fields"] if replay_fields is None else replay_fields)
    fields, execution = research_panels(raw, list(dict.fromkeys([*selected, config.reference_price, config.execution_price])),
                                       config, strict_fields(plan))
    fields["_execution_quotes"] = execution
    del raw
    if "materialized_range" in plan:
        # Earlier-only symbols are still part of the frozen universe used by cross-sectional operators.
        fields = {name: frame.reindex(columns=plan["symbols"], copy=False) for name, frame in fields.items()}
    plan["panel_seconds"] = time.monotonic() - before_panel
    return plan, fields


def compute_signal(runtime, definition, fields, prices, strict=()):
    book = prices.attrs.get("financial_book")
    projection = book.bind(prices) if book else None
    value = runtime.compute(definition.expression, {key: fields[key] for key in definition.fields},
                            definition.versions, financial=projection)
    if not isinstance(value, pd.DataFrame):
        value = pd.DataFrame(value, index=prices.index, columns=prices.columns)
    required = set(definition.fields).intersection(strict)
    if projection:
        value = value.where(projection.valid).replace([np.inf, -np.inf], np.nan)
        value.attrs = {"preserve_missing": True}
        book.last = projection
    elif required:
        for name in required:
            value = value.where(fields[name].notna())
        value.attrs["preserve_missing"] = True
    if prices.attrs.get("stock_universe"):
        value = value.where(prices.notna())
        value.attrs["preserve_missing"] = True
    return value


def formula_values(runtime, definition, fields, prices, meter, strict=()):
    meter.check(prices.size * 8 * (4 + 2 * definition.depth))
    if "_minute_value" in fields:
        return fields["_minute_value"]
    grouped = any(fields[key].attrs.get("classification") for key in definition.fields)
    inputs = {key: fields[key] if prices.attrs.get("financial_book") or grouped or key in strict or prices.attrs.get("stock_universe")
              else fields[key].fillna(0) for key in definition.fields}
    return compute_signal(runtime, definition, inputs, prices, strict)


def parameter_nodes(tree):
    return [node for node in ast.walk(tree) if isinstance(node, ast.Constant)][:3]


def parameter_variants(expression, suggestions=None):
    tree = ast.parse(expression, mode="eval")
    constants = parameter_nodes(tree)
    if suggestions:
        originals = [node.value for node in constants]
        for suggestion in suggestions[:2]:
            parameters = suggestion.get("parameters")
            if not isinstance(parameters, dict) or not parameters:
                continue
            allowed = {str(i): node for i, node in enumerate(constants)}
            if any(key not in allowed or type(value) not in (int, float) or not abs(value) <= 1e100
                   or (type(allowed[key].value) is int and type(value) is not int)
                   for key, value in parameters.items()):
                continue
            for key, value in parameters.items():
                allowed[key].value = value
            yield ast.unparse(tree)
            for node, original in zip(constants, originals):
                node.value = original
        return
    for node in constants:
        original = node.value
        # Keep integer windows integral and avoid replacing a unit window with zero.
        step = (max(1, round(abs(original) * .25)) if type(original) is int
                else abs(original) * .25 or .1)
        for value in (original - step, original + step):
            node.value = value
            yield ast.unparse(tree)
        node.value = original


def tune_parameters(runtime, definition, value, fields, prices, config, meter, guard, warmup, suggestions=None, *, strict=()):
    start, end = utc(config.test_start), utc(config.test_end)
    mask = (prices.index >= start) & (prices.index <= end)
    target, _ = forward_labels(prices, config.horizon, delay=config.execution_delay, start=start, end=end)
    target = target.loc[mask]

    def pearson(matrix):
        signal = clean_signal(matrix.loc[mask])
        if config.mode == "cross_sectional":
            return row_correlations(signal, target, config.min_samples)
        return signal.rolling(config.ic_window, min_periods=config.min_samples).corr(target).mean(axis=1)

    # Hold one wide prediction matrix at a time. Compare on the intersection of
    # valid dates so a variant cannot win solely by dropping difficult dates.
    definitions = [definition]
    series = [pearson(value)]
    seen = {definition.id}
    for expression in parameter_variants(definition.expression, suggestions):
        guard()
        try:
            variant = runtime.parse(expression, fields, definition.versions, categorical={
                key for key, value in fields.items() if value.attrs.get("classification")})
            if variant.id in seen or runtime.history(variant.expression, variant.versions) > warmup:
                continue
        except (ValueError, TypeError, OverflowError):
            continue
        seen.add(variant.id)
        try:
            scores = pearson(formula_values(runtime, variant, fields, prices, meter, strict))
        except BudgetExceeded:
            raise
        except ValueError:
            if not prices.attrs.get("financial_book"):
                raise
            continue
        if scores.count() >= config.min_samples:
            definitions.append(variant)
            series.append(scores)
    paired = pd.concat(series, axis=1).dropna()
    enough = len(paired) >= config.min_samples
    means = [finite(mean) for mean in paired.mean()] if enough else [None] * len(series)
    best = max(range(len(means)), key=lambda i: abs(means[i])) if enough else 0
    summary = {
        "baseline_expression": definition.expression, "selected_expression": definitions[best].expression,
        "horizon": config.horizon, "common_periods": len(paired),
        "source": "llm" if suggestions else "local",
        "trials": [{"expression": d.expression, "ic": ic} for d, ic in zip(definitions, means)],
    }
    return definitions[best], summary


def validate_candidates(store, task, dataset, drafts, guard, *, training_panels=None):
    if not drafts:
        return [], None
    meter = Meter(Budget(memory_mb=task.get("memory_mb", 2048), seconds=task.get("time_budget", 300),
                         scan_bytes=RESEARCH_SCAN_BYTES))
    config = EvaluationConfig(**task["evaluation"])
    base_protocol = ResearchProtocol(**task["research"])
    library, runtime = FactorLibrary(store), Runtime(store)
    phase = "training" if base_protocol.version == 5 else "validation"
    if phase == "training":
        if training_panels is None:
            raise ValueError("训练择参需要本任务的训练面板")
        plan, fields = training_panels
        if plan["phase"] != "training" or fields[config.reference_price].index.max() > utc(config.train_end):
            raise ValueError("训练择参读取超出训练截止")
    else:
        required = {field for definition, _ in drafts for field in definition.fields}
        plan, fields = stage_panels(store, task, phase, meter,
                                    validation_fields=[field for field in task["fields"] if field in required])
        store.put("task", {**store.get("task", task["id"]), "validation_plan": plan})
    strict = strict_fields(plan)
    prices, execution = fields[config.reference_price], fields["_execution_quotes"]
    included = prices.index >= utc(task["input_start"])
    results = []
    lineage = source_lineage(store, task)
    def assess():
        for definition, node_id in drafts:
            guard()
            node = store.get("node", node_id)
            protocol = direction_protocol(base_protocol, plan.get("fundamental"),
                                          (node.get("fundamental") or {}).get("direction"))
            value = formula_values(runtime, definition, fields, prices, meter, strict)
            stats = horizon_statistics(value, prices, selection_config(config, task), protocol, meter)
            try:
                selected = choose_configuration(config, protocol, stats)
            except ValueError as error:
                store.put("node", {**node, "validation_status": "unavailable", "validation_error": str(error),
                                   "horizon_statistics": stats})
                continue
            yield node, definition, stats, selected, value, protocol

    for node, definition, stats, selected, value, protocol in assess():
        tuning = None
        if protocol.tune_parameters:
            refined, tuning = tune_parameters(runtime, definition, value, fields, prices,
                                             selection_config(selected, task), meter, guard,
                                             plan["warmup_bars"], node.get("parameter_variants"), strict=strict)
            if refined.id != definition.id:
                definition = refined
                del value
                value = formula_values(runtime, definition, fields, prices, meter, strict)
                stats = horizon_statistics(value, prices, selection_config(selected, task), protocol, meter)
                # Keep the comparison horizon fixed. A direction explicitly
                # requested by the researcher still takes precedence.
                tuned_ic = next(row["ic"] for row in tuning["trials"] if row["expression"] == definition.expression)
                if protocol.fixed_direction is None and tuned_ic:
                    selected = replace(selected, direction=-1 if tuned_ic < 0 else 1)
        evidence = None
        if protocol.selection_version:
            from .training_choice import select_daily, Unresolved
            try:
                selected, evidence = select_daily(value, prices, execution, task, config, protocol, meter, node)
            except Unresolved as exc:
                store.put("node", dict(node, validation_status="filtered", validation_error=str(exc),
                                       training_choice=exc.evidence))
                continue
            node["training_choice"] = evidence
        report = evaluate(value.loc[included], prices.loc[included], selection_config(selected, task),
                          execution.loc[included], aligned=True, purpose=phase)
        if evidence:
            report.update(training_choice=evidence, adjusted_ic=None if report["ic"] is None else selected.direction*report["ic"])
        report["horizon_statistics"] = stats
        if tuning is not None:
            tuning["phase"] = phase
            report["parameter_tuning"] = tuning
        route = None
        if node.get("fundamental"):
            route = classify(definition.expression, plan["fundamental"], node["fundamental"]["direction"],
                             categorical_fields(plan["auxiliary_sources"]))
            # Parameter trials may have left another expression's provenance in the book.
            value = formula_values(runtime, definition, fields, prices, meter, strict)
            projection = prices.attrs["financial_book"].last
            cfg = selection_config(selected, task)
            report["comparison"] = comparison(route, runtime, definition, fields, prices, execution,
                                                value, cfg, meter, phase)
        if node.get("screen"):
            from .screening import score
            details = score(report,value.loc[included],prices.loc[included],node,task.get("screen_blocks",4))
            report["screening"] = details
            node.update(training_score=details, score=details["score"],
                        training_horizon_scores={h:abs(x["ic"]) for h,x in stats["periods"].items() if x.get("ic") is not None})
        node["selected_expression"] = definition.expression
        if node.get("l1_choice"):
            report["l1_choice"]=node["l1_choice"]
        record = library.archive(definition, value, report, task["id"], dataset, input_plan=plan, node=node)
        if route:
            report["financial_trace"] = save_trace(store, task["id"], record["id"], phase,
                                                   projection, value, cfg, meter)
            record.update(fundamental=route, report=report)
        keys = ("dataset_id", "dataset_version", "stock_universe", "l1", "auxiliary_sources", "engine", "fields", "symbols", "all_symbols",
                "input_start", "warmup_bars", "memory_mb", "time_budget", "research")
        snapshot = {key: task[key] for key in keys if key in task}
        snapshot["dataset_version"] = dataset["version"]
        snapshot["evaluation"] = asdict(selected)
        snapshot["research"] = asdict(protocol)
        if route:
            key = route["direction"]
            snapshot["fundamental"] = {key: task["fundamental"][key]}
            snapshot["financial_contract"] = {"route": route, "rules": "pit-v1",
                                              "fields": plan["financial_schema"], "caps": plan["fundamental"]["caps"]}
        frozen = {"id": record["id"], "factor_id": record["id"], "task": snapshot,
                            "formula_id": definition.id, "expression": definition.expression,
                            "operator_versions": definition.versions, "lineage": lineage}
        if evidence:
            frozen["training_choice"] = record["training_choice"] = evidence
        if protocol.version == 5 and plan.get("phase") == "training":
            frozen["training_symbols"] = plan["symbols"]
        if node.get("screen"):
            record["pending_snapshot"] = frozen
        else:
            store.put("frozen_research", frozen)
            record["freeze_id"] = frozen["id"]
        record = store.put("factor", {**record, "engine": task["engine"],
                                     **({"admission_mode": "test", "report_range": [config.report_start, config.report_end]}
                                        if protocol.version >= 4 else {})})
        if record.get("exploratory_industry"):
            record = library.admit(record["id"])
        if protocol.version >= 4:
            from .data_jobs import enqueue_frozen_test
            if not node.get("screen"):
                enqueue_frozen_test(store, record, frozen, enqueue=True)
        else:
            record = library.admit(record["id"])
        results.append(record["id"])
        store.put("node", {**node, "factor_id": record["id"], "decision": record.get("decision"),
                           **({"parameter_tuning": tuning} if tuning else {}),
                           "selection_phase": phase, "validation_status": "completed"})
    return results, plan


def register_test_use(store, frozen, config):
    start, end = utc(config.test_start), utc(config.test_end)
    sources = set(frozen["lineage"])
    status = "independent"
    with store.connect(immediate=True) as db:
        prior = store.find("test_use", frozen["id"], db)
        if prior:
            return prior["status"]
        # Compare against ranges already used by an earlier evaluation or search.
        for other in store.list("test_use", db):
            if sources.intersection(other["lineage"]) and start <= utc(other["end"]) and utc(other["start"]) <= end:
                status = "retest"
                break
        if status == "independent":
            for task in store.list("task", db):
                if not task.get("input_plan") or not task.get("evaluation") or not task.get("dataset_id"):
                    continue
                try:
                    if not sources.intersection(source_lineage(store, task, db)):
                        continue
                    effective = task["input_plan"]["effective_range"]
                    # Training and validation fit the same source up to validation_end.
                    last = task["evaluation"].get("validation_end") if task.get("validation_plan") else effective["last"]
                    if start <= utc(last) and utc(effective["first"]) <= end:
                        status = "previously_exposed"
                        break
                except (KeyError, ValueError, TypeError):
                    status = "unverified"
        store.put("test_use", {"id": frozen["id"], "start": config.test_start, "end": config.test_end,
                              "lineage": frozen["lineage"], "status": status}, db)
    return status


def replay_frozen(store, frozen, phase, meter, *, include_evidence=False):
    runtime = Runtime(store)
    task = frozen["task"]
    original = EvaluationConfig(**task["evaluation"])
    config = selection_config(original, task) if phase == "training" else phase_config(original, phase)
    definition = runtime.parse(frozen["expression"], {*task["fields"], config.reference_price, config.execution_price},
                               frozen["operator_versions"], categorical=categorical_fields(task.get("auxiliary_sources", [])))
    if definition.id != frozen["formula_id"]:
        raise ValueError("冻结公式定义与原版本不一致")
    if (task.get("l1") or {}).get("version")==2:
        from .l1_signals import daily
        c=task["l1"]["choice"]
        plan,p,values=daily(store,task,original,meter,phase,runtime,[(definition,c["window"],c["method"])],meter.check)
        return plan,values[0],p,p,config
    replay = phase in {"test", "holdout"}
    history = None if runtime.stateful(definition.expression, definition.versions) else runtime.history(
        definition.expression, definition.versions)
    plan, fields = stage_panels(store, task, phase, meter, freeze_id=frozen["id"],
                                replay_fields=definition.fields if replay else None,
                                replay_history=history if replay else 0,
                                validation_fields=definition.fields if not replay and task.get("fundamental") else None)
    prices = fields[config.reference_price]
    values = formula_values(runtime, definition, fields, prices, meter, strict_fields(plan))
    if task.get("financial_contract"):
        contract = task["financial_contract"]
        if (contract["rules"] != "pit-v1" or contract["caps"] != plan["fundamental"]["caps"]
                or any(contract["fields"].get(k) != v for k, v in plan["financial_schema"].items())):
            raise ValueError("冻结财务口径或依赖版本发生变化")
    if task.get("financial_contract") and include_evidence:
        projection = prices.attrs["financial_book"].last
        route = contract["route"]
        plan["comparison"] = comparison(route, runtime, definition, fields, prices, fields["_execution_quotes"],
                                        values, config, meter, phase)
        plan["financial_trace"] = save_trace(store, store.get("factor", frozen["id"])["task_id"], frozen["id"],
                                            phase, projection, values, config, meter)
    actual = prices.index >= utc(config.test_start if "materialized_range" in plan else task["input_start"])
    return plan, values.loc[actual], prices.loc[actual], fields["_execution_quotes"].loc[actual], config


def backfill_decay(store, factor_id, meter):
    """Replay an existing test only, without re-admission or rewriting the saved report."""
    factor = store.get("factor", factor_id)
    ident = factor["freeze_id"]
    saved = store.get("holdout_report", ident)
    if saved["factor_id"] != factor_id or saved["report"]["purpose"] not in {"admission_test", "independent_test"}:
        raise ValueError("未找到对应的冻结测试报告")
    if not saved["report"].get("ic_decay") and not store.find("ic_decay", ident):
        frozen = store.get("frozen_research", ident)
        _, value, prices, _, config = replay_frozen(store, frozen, "test", meter)
        data = ic_decay(value, prices, config, meter)
        store.put("ic_decay", {"id": ident, "factor_id": factor_id, "data": data})
    return ident


def independent_report(store, factor_id, meter, *, purpose=None):
    if purpose not in {None, "backfill", "report_only"}:
        raise ValueError("报告用途无效")
    factor = store.get("factor", factor_id)
    if not factor.get("freeze_id"):
        raise ValueError("独立测试需要已冻结候选")
    frozen = store.get("frozen_research", factor["freeze_id"])
    admission = factor.get("admission_mode") == "test" and purpose is None and not factor.get("exploratory_industry")
    backfill = purpose == "backfill"
    if backfill and (factor["status"] != "active" or factor.get("admission_mode") == "test"):
        raise ValueError("仅支持对历史正式因子生成可比测试证据")
    kind = "admission_backfill" if backfill else "holdout_report"
    ident = frozen["id"] + ":holdout" if purpose == "report_only" else frozen["id"]
    cached = store.find(kind, ident)
    missing_values = cached and (admission or backfill) and not store.path(cached["evidence"]["values_path"]).is_file()
    if cached and not missing_values:
        if admission:
            FactorLibrary(store).admit(factor_id)
        return cached
    phase = "holdout" if purpose == "report_only" else "test"
    status = "selection" if admission or backfill else register_test_use(store, frozen, phase_config(
        EvaluationConfig(**frozen["task"]["evaluation"]), phase))
    plan, value, prices, execution, config = replay_frozen(store, frozen, phase, meter, include_evidence=True)
    use = "admission_test" if admission or backfill else purpose or "independent_test"
    report = evaluate(value, prices, config, execution, aligned=True, purpose=use, meter=meter)
    if frozen.get("training_choice"):
        report["adjusted_ic"] = None if report["ic"] is None else config.direction*report["ic"]
    report["horizon_statistics"] = horizon_statistics(value, prices, config, ResearchProtocol(**frozen["task"]["research"]),
                                                       meter, selected_report=report)
    if (plan.get("l1") or {}).get("choice"):
        report["l1_choice"]=plan["l1"]["choice"]
    report["ic_decay"] = ic_decay(value, prices, config, meter)
    if "financial_trace" in plan:
        report["financial_trace"] = plan.pop("financial_trace")
        report["comparison"] = plan.pop("comparison")
    result = {"id": ident, "factor_id": factor_id, "independence": status, "report": report, "input_plan": plan}
    if admission or backfill:
        result["evidence"] = FactorLibrary(store).record_test_evidence(factor, frozen, value, report, plan)
    with store.connect(immediate=True) as db:
        saved = store.find(kind, ident, db) or store.put(kind, result, db)
    if admission:
        FactorLibrary(store).admit(factor_id)
    return saved
