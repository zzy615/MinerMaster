"""Local process coordinator, persisted task state, and shared engine pipeline."""
from dataclasses import asdict
from collections import Counter, deque
import multiprocessing as mp
from pathlib import Path
import threading
import time
import traceback
import importlib.util
import os
import re

import numpy as np
import pandas as pd
import psutil

from .evaluation import clean_signal, evaluate, forward_labels, utc
from .financial_evidence import strict_fields
from . import fundamental
from .research_protocol import ResearchProtocol, research_config
from .research_run import compute_signal, source_lineage, validate_candidates
from .auxiliary import sources_for
from .config import Settings
from .formula import LEGACY_RANDOM_OPERATORS, Runtime, builtin_catalog, candidate_complexity, operator_references
from .financial_periods import OPERATORS as FINANCIAL_OPERATORS
from .library import FactorLibrary
from .llm import DeepSeek, economic_hypothesis
from .research import Bandit, branch_signature, prepare_operators, publish_round, retrieve_memory, training_operator_versions
from .research_input import prepare, research_panels, universe_version
from .resources import ResourcePool, process_tree_rss, stop_process_tree
from .search import alphaforge_search, genetic_search, panel_score, random_search
from .store import Workspace, dataset_inputs, uid

ENGINES = ["random", "gplearn", "alphaforge", "minermaster"]


def validate_job(store, job):
    if job.get("engine") not in ENGINES:
        raise ValueError("未知引擎")
    try:
        config, protocol = research_config(job)
    except TypeError as exc:
        raise ValueError("评估配置包含未知参数") from exc
    dataset = store.get("dataset", job["dataset_id"])
    if dataset.get("financial_profile") or dataset.get("financial_imputation"):
        raise ValueError("严格财务数据须作为日线行情的辅助数据集")
    from .l1_input import validate
    if not validate(dataset, job, config) and dataset["data_type"] not in ("bars", "financials"):
        raise ValueError("引擎需要唯一面板输入，请先登记事件转换")
    if job.get("l1") and job["l1"].get("version")!=2 and not job.get("rerun_of") and not job.get("id"):
        raise ValueError("旧版 L1 仅可回放，请重新选择研究模式")
    fields = job.get("fields")
    if not fields or any(not str(f).isidentifier() for f in fields):
        raise ValueError("需要可用的公式字段名称")
    available = {f["mapped_to"] for f in dataset["fields"]}
    auxiliary = sources_for(store, job, dataset)
    directions = fundamental.settings(job, dataset, auxiliary, config, protocol)
    if directions and not directions["enabled"]:
        raise ValueError("没有可用的基本面方向：" + "，".join(directions["unavailable"].values()))
    extras = {alias for _, source in auxiliary for alias in source["fields"].values()}
    if not set(fields) <= available | extras or not {config.reference_price, config.execution_price} <= available:
        raise ValueError("数据集缺少所选字段或价格列")
    if job.get("symbols") and dataset.get("symbols") and not set(job["symbols"]).issubset(dataset["symbols"]):
        raise ValueError("数据集中不存在部分所选标的")
    if min(job.get("max_candidates", 10), job.get("time_budget", 300), job.get("memory_mb", 2048)) <= 0:
        raise ValueError("任务预算必须为正")
    if job["engine"] == "minermaster" and (not job.get("idea") or job.get("max_calls", 10) < 1):
        raise ValueError("MinerMaster 需要想法和调用预算")
    if job["engine"] == "minermaster" and not (job.get("l1") or {}).get("formula") and not os.getenv(Settings.load().llm_key_env):
        raise ValueError("缺少 DEEPSEEK_API_KEY 环境变量")
    if job["engine"] in ("gplearn", "alphaforge") and not importlib.util.find_spec("gplearn" if job["engine"] == "gplearn" else "torch"):
        raise ValueError("所选引擎缺少依赖，请安装对应锁定文件")
    return config, dataset


def run_job(root, ident):
    store = Workspace(root)
    with store.connect(immediate=True) as db:
        task = store.get("task", ident, db)
        if task["status"] == "cancelled":
            return
        task.update(status="running", started_at=time.time())
        store.put("task", task, db)
    started = time.monotonic()
    process = psutil.Process()
    peak_rss = process.memory_info().rss
    try:
        config, dataset = validate_job(store, task)
        if psutil.Process().memory_info().rss >= task.get("memory_mb", 2048) * 1024**2:
            raise MemoryError("任务启动内存已超过预算")
        if time.monotonic() - started >= task.get("time_budget", 300):
            raise TimeoutError("任务时间预算耗尽")
        if type(task.get("time_budget", 300)) is float and task["time_budget"] < 1:
            raise TimeoutError("任务时间预算不足以启动读取")
        if (task.get("l1") or {}).get("version")==2:
            from .l1_signals import run
            return run(store,task,config,dataset)
        input_started = time.monotonic()
        input_plan, raw = prepare(store, task)
        task["stage_seconds"] = {"research_input": time.monotonic() - input_started}
        if task.get("l1"):
            dataset = {**dataset, "l1_scope": input_plan["input_fingerprint"], "frequency": input_plan["frequency"]}
        task["input_plan"] = input_plan
        store.put("task", task)
        selected = list(dict.fromkeys(task["fields"] + [config.reference_price, config.execution_price]))
        panel_started = time.monotonic()
        strict = strict_fields(input_plan)
        fields, execution_prices = research_panels(raw, selected, config, strict)
        del raw
        task["stage_seconds"]["panel"] = time.monotonic() - panel_started
        store.put("task", task)
        ref_prices = fields[config.reference_price]
        from .industry import categorical_fields, exploratory
        categories = categorical_fields(input_plan.get("auxiliary_sources", []))
        industry_exploration = exploratory(input_plan.get("auxiliary_sources", []))
        formula_fields = {k: fields[k] if task.get("fundamental") or k in strict or input_plan.get("stock_universe") else fields[k].fillna(0)
                          for k in task["fields"]}
        runtime, library = Runtime(store), FactorLibrary(store)
        actual = ref_prices.index >= utc(input_plan["start"]) if input_plan["start"] else np.ones(len(ref_prices), dtype=bool)
        training = (ref_prices.index <= utc(config.train_end)) & actual
        protocol = ResearchProtocol(**task["research"]) if task.get("research") is not None else None
        train_prices = ref_prices.loc[training]
        directions = input_plan.get("fundamental")
        horizons = protocol.training_horizons if protocol else (config.horizon,)
        if directions:
            horizons = sorted({h for key in directions["enabled"]
                               for h in fundamental.direction_protocol(protocol, directions, key).training_horizons})
        def label_for(horizon):
            labels, excluded = forward_labels(train_prices, horizon, delay=config.execution_delay if protocol else 0,
                                              start=input_plan["start"], end=config.train_end)
            if job_uses_genetic:
                for name in strict.intersection(formula_fields):
                    labels = labels.where(formula_fields[name].loc[training].notna())
            return labels, excluded
        job_uses_genetic = task["engine"] == "gplearn"
        label_coverage, training_periods = {}, []
        common = np.ones(len(train_prices), dtype=bool)
        for horizon in horizons:
            label, excluded = label_for(horizon)
            available = label.notna().any(axis=1).to_numpy()
            periods = int(available.sum())
            label_coverage[str(horizon)] = {"valid_periods": periods, "excluded_boundary_bars": excluded}
            del label
            if (periods if protocol else len(train_prices)) >= config.min_samples:
                training_periods.append(horizon)
                if protocol:
                    common &= available
        if protocol:
            task["training_label_exclusions"] = {h: entry["excluded_boundary_bars"] for h, entry in label_coverage.items()}
            task["training_labels"] = {"periods": label_coverage, "scored_horizons": training_periods,
                                       "common_periods": int(common.sum())}
            store.put("task", task)
        scoped_symbols = input_plan["symbols"]
        if not training_periods or int(common.sum()) < config.min_samples:
            raise ValueError("候选训练周期的共同有效样本不足")
        versions = task.get("operator_versions", {})
        seen = set()
        results = []
        drafts = []
        staged = (protocol and protocol.version == 5 and task["engine"] == "minermaster"
                  and config.mode == "cross_sectional" and dataset["asset_class"] in ("equity","stock"))
        if staged:
            from . import screening
            history = screening.peers(store, dataset, config)
            fields["_execution_quotes"] = execution_prices
        training_scope = ({"lineage": source_lineage(store, task), "start": task["input_start"],
                           "end": config.train_end} if protocol else None)
        if training_scope:
            versions = training_operator_versions(store, versions, training_scope)
            task["training_operator_versions"] = versions.copy()
            store.put("task", task)

        def guard():
            nonlocal peak_rss
            state = store.get("task", ident)
            cancelled = any(r["id"] == ident for r in store.list("cancellation"))
            if cancelled or state["status"] in ("cancelling", "cancelled"):
                raise InterruptedError("任务取消")
            if time.monotonic() - started >= task.get("time_budget", 300):
                raise TimeoutError("任务时间预算耗尽")
            memory_info = process.memory_info()
            peak_rss = max(peak_rss, getattr(memory_info, "peak_wset", memory_info.rss))
            if memory_info.rss > task.get("memory_mb", 2048) * 1024**2:
                raise MemoryError("任务内存预算耗尽")

        def values(expression):
            guard()
            definition = runtime.parse(expression, formula_fields, versions, categorical=categories)
            if input_plan["start"] and runtime.history(expression, definition.versions) > input_plan["warmup_bars"]:
                raise ValueError("公式历史依赖超过任务预热预算")
            key = store.cache_key({"formula_id": definition.id, "dataset_id": dataset["id"], "version": dataset["version"],
                                   **({"input_fingerprint": input_plan["input_fingerprint"]} if "input_fingerprint" in input_plan else {}),
                                   "mode": config.mode, "timezone": dataset["timezone"],
                                   "symbols": scoped_symbols,
                                   "input_start": input_plan["start"], "input_end": input_plan["end"],
                                   "warmup_start": input_plan["warmup_start"], "warmup_bars": input_plan["warmup_bars"],
                                   "input_columns": input_plan["columns"],
                                   "timestamp_semantics": dataset.get("timestamp_semantics"),
                                   "preprocessing": "original-financial-v1" if strict else "fill-zero-v1"})
            cache = store.path(f"cache/{key}.parquet")
            if not task.get("l1") and cache.exists():
                output = pd.read_parquet(cache)
                if input_plan.get("stock_universe") or strict.intersection(definition.fields):
                    output.attrs["preserve_missing"] = True
                return output
            buffer_bytes = ref_prices.size * 8 * (4 + 2 * definition.depth)
            if psutil.Process().memory_info().rss + buffer_bytes > task.get("memory_mb", 2048) * 1024**2:
                raise ValueError("公式中间面板预计超过任务内存预算")
            inputs = fields if categories.intersection(definition.fields) else formula_fields
            output = clean_signal(compute_signal(runtime, definition, inputs, ref_prices, strict))
            if task.get("l1"):
                return output
            stage = store.path(f"cache/{key}.{uid()}.tmp")
            try:
                output.to_parquet(stage, compression="zstd")
                os.replace(stage, cache)
            except OSError:
                if stage.exists():
                    stage.unlink()
            return output

        def training_scores(output, direction=None):
            if direction:
                from .evaluation import row_correlations
                periods = fundamental.direction_protocol(protocol, directions, direction).training_horizons
                scores = {}
                for h in periods:
                    guard()
                    target, _ = label_for(h)
                    ic = row_correlations(output.loc[train_prices.index], target, config.min_samples)
                    if ic.count() >= config.min_samples:
                        scores[str(h)] = ic
                common_scores = pd.DataFrame(scores).dropna()
                if len(common_scores) < config.min_samples:
                    raise ValueError("方向内共同有效训练日期不足")
                by_period = common_scores.mean().abs().to_dict()
                return float(np.mean(list(by_period.values()))), by_period
            signal = output.loc[train_prices.index[common]]
            details = {}
            for horizon in training_periods:
                guard()
                labels, _ = label_for(horizon)
                details[str(horizon)] = panel_score(signal, labels.loc[signal.index], config.mode, config.min_samples)
                del labels
            return float(np.mean(list(details.values()))), details

        def score(expression):
            return training_scores(values(expression))[0]

        def candidate(expression, branch=None, parent=None, round_number=None, parameter_variants=None, hypothesis=None, research_route=None):
            guard()
            node_started = time.monotonic()
            definition = runtime.parse(expression, formula_fields, versions, categorical=categories)
            node = {"task_id": ident, "parent_id": parent, "branch_id": branch, "round": round_number,
                    "expression": expression, "operator_versions": definition.versions, "status": "running"}
            if research_route:
                node["fundamental"] = research_route
            if isinstance(parameter_variants, list):
                node["parameter_variants"] = [p for p in parameter_variants[:2] if isinstance(p, dict)]
            if hypothesis:
                node["economic_hypothesis"] = {**hypothesis, "field_roles": {
                    key: value for key, value in hypothesis["field_roles"].items() if key in definition.fields}}
            node = store.put("node", node)
            try:
                if definition.id in seen:
                    node["status"] = "duplicate"
                    return None, 0, node["id"]
                if len(results) + len(drafts) >= task.get("max_candidates", 10):
                    raise ValueError("候选预算耗尽")
                seen.add(definition.id)
                if staged:
                    if input_plan["start"] and runtime.history(expression, definition.versions) > input_plan["warmup_bars"]:
                        raise ValueError("公式历史依赖超过任务预热预算")
                    periods = (fundamental.direction_protocol(protocol, directions, research_route["direction"]).training_horizons
                               if research_route else training_periods)
                    audit, error = screening.sample(runtime, definition, fields, ref_prices, strict, config,
                                                    periods, task, library, history, guard)
                    node.update(screen=audit, fields=definition.fields, status="completed", score=0.,
                                hypothesis=task.get("idea",""), validation_status="filtered", screen_error=error)
                    store.put("node",node)
                    if error:
                        return None, 0., node["id"]
                    ids, _ = validate_candidates(store,task,dataset,[(definition,node["id"])],guard,
                                                 training_panels=(input_plan,fields))
                    node.update(store.get("node",node["id"]))
                    if not ids:
                        return None, 0., node["id"]
                    results.extend(ids)
                    return {"training": True, "operator_versions": definition.versions}, node["score"], node["id"]
                factor = values(expression)
                if protocol:
                    quality, by_horizon = training_scores(factor, (research_route or {}).get("direction"))
                    node.update(status="completed", score=quality, validation_status="pending",
                                hypothesis=task.get("idea", ""), fields=definition.fields, training_horizon_scores=by_horizon)
                    drafts.append((definition, node["id"]))
                    return {"training": True, "operator_versions": definition.versions}, quality, node["id"]
                report = evaluate(factor.loc[actual], ref_prices.loc[actual], config,
                                  execution_prices=execution_prices.loc[actual])
                record = library.archive(definition, factor, report, ident, dataset, input_plan=input_plan, node=node)
                record["engine"] = task["engine"]
                store.put("factor", record)
                record = library.admit(record["id"])
                quality, by_horizon = training_scores(factor)
                node.update(status="completed", factor_id=record["id"], score=quality,
                            hypothesis=task.get("idea", ""), decision=record["decision"], fields=definition.fields,
                            training_horizon_scores=by_horizon)
                results.append(record["id"])
                return record, quality, node["id"]
            except Exception as exc:
                node.update(status="failed", error=str(exc))
                raise
            finally:
                node["cost"] = {"compute_seconds": time.monotonic()-node_started}
                store.put("node", node)
                current = store.get("task", ident)
                current.update(completed_candidates=len(results) + len(drafts), result_ids=[] if staged else results,
                               elapsed_seconds=time.monotonic()-started)
                store.put("task", current)

        count, seed = task.get("max_candidates", 10), task.get("seed", 0)
        llm = None
        if task["engine"] == "minermaster":
            llm = DeepSeek(store, ident, max_calls=task.get("max_calls", 10))
            llm.structured = task.get("hypothesis_version") == 2
            def operator_context(*, followup=False):
                from .alpha_operators import OPERATORS
                idea = task["idea"].casefold()
                preferred = {
                    "ts_cov": ("协方差", "相关", "cov", "corr"), "ts_beta": ("回归", "beta"),
                    "ts_reg_resid": ("回归", "残差", "resid"), "ts_reg_r2": ("趋势", "regress", "r2"),
                    "ts_trend_resid": ("趋势", "残差", "trend"), "ts_sma": ("平滑", "均线", "smooth"),
                    "ts_count": ("次数", "频率", "count"), "ts_product": ("累乘", "收益", "compound"),
                    "ts_max_age": ("极值", "最高", "high"), "ts_min_age": ("极值", "最低", "low"),
                }
                initial = {"sign", "maximum", "minimum", "cs_scale", "ts_wma", "ts_argmax", "ts_argmin"}
                catalog = []
                for entry in builtin_catalog():
                    name = entry["name"]
                    if entry.get("requires") == "financial" and not directions:
                        continue
                    if entry.get("requires") == "industry" and not categories:
                        continue
                    if (followup or name not in OPERATORS or entry.get("requires") or name in initial
                            or any(term in idea for term in preferred.get(name, ()))):
                        catalog.append(entry)
                catalog += [store.get("operator", f"{name}@{version}") for name, version in versions.items()]
                return catalog
            def research_summary(response):
                summary = response.get("research_summary")
                if not isinstance(summary, dict):
                    return None
                fields = ("economic_basis", "hypothesis", "approaches", "next_steps")
                result = {key: summary[key] for key in fields if isinstance(summary.get(key), (str, list))}
                if result:
                    result["expressions"] = [item["expression"] for item in response["branches"]]
                return result

            idea = task["idea"] + fundamental.instructions(directions)
            initial = llm.propose(idea, task["fields"], operator_context())
            order = fundamental.priority_order(directions) if directions else []
            arm_routes, attempts = {}, Counter()
            task["refined_hypothesis"] = initial["hypothesis"]
            root_node = store.put("node", {"task_id": ident, "status": "hypothesis", "hypothesis": initial["hypothesis"], "parent_id": None,
                                            "cost": {"llm_calls": llm.calls, "llm_tokens": llm.tokens}})
            from . import patterns
            regularize = staged or task.get("hypothesis_version") == 2
            learn = regularize and bool(training_scope) and not industry_exploration
            experience = ([] if industry_exploration or regularize else retrieve_memory(
                store, task["idea"], dataset["asset_class"], config.mode, training_scope=training_scope))
            seen_in_history = {row.get("expression") for row in experience}
            submitted, recalled = [], []
            bandit = Bandit([], task.get("exploration", 1.4), task.get("stall_limit", 3), task.get("stall_penalty", .5))
            parents, queues, by_name, by_shape, paused = {}, {}, {}, {}, {}
            active, proposed = set(), set()
            deferred = []
            attempted = 0
            active_limit = min(task.get("active_branch_limit", 6), count)
            if active_limit < 1:
                raise ValueError("活跃分支上限必须为正")
            rounds = task.get("rounds", 2)
            if rounds < 1:
                raise ValueError("轮数必须为正")
            rounds = min(rounds, count)
            per_round, extra = divmod(count, rounds)
            supplemental = False

            def branch_event(arm, number, action, reason):
                stats = bandit.arms[arm]
                store.put("branch_event", {"task_id": ident, "branch_id": arm, "round": number,
                                          "action": action, "reason": reason, "node_id": parents[arm],
                                          "direction": arm_routes.get(arm),
                                          "attempts": stats["count"], "total_reward": stats["reward"],
                                          "scored": stats["scored"], "branch_mean": stats["mean"]})

            def lowest_priority(options):
                return min(options, key=lambda arm: (bool(queues[arm]), bandit.priority(arm, attempted), arm))

            def register_pending(number):
                retained = []
                for name, shape, proposal, definition in deferred:
                    arm = by_shape.get(shape, by_name.get(name))
                    if arm is None:
                        if len(active) >= active_limit:
                            retained.append((name, shape, proposal, definition))
                            continue
                        arm = str(len(queues))
                        active.add(arm)
                        bandit.register(arm)
                        if directions:
                            arm_routes[arm] = proposal["route"]["direction"]
                        queues[arm] = deque()
                        parents[arm] = store.put("node", {"task_id": ident, "parent_id": root_node["id"],
                            "branch_id": arm, "hypothesis": proposal["name"], "reason": proposal.get("reason"),
                            "economic_hypothesis": economic_hypothesis(proposal),
                            "round": number, "status": "direction", "fundamental": proposal.get("route")})["id"]
                        branch_event(arm, number, "added", "初始候选方向" if number == 1 and not attempted else "后续提议包含不同研究方向")
                    by_shape.setdefault(shape, arm)
                    by_name.setdefault(name, arm)
                    queues[arm].append((proposal, definition))
                deferred[:] = retained

            def intake(response, number, operators, references, summaries):
                operators.extend(response.get("operator_candidates", []))
                references.extend(response.get("operator_references", []))
                summary = research_summary(response)
                if summary:
                    summaries.append(summary)
                ordered = sorted(response["branches"], key=lambda branch: branch["expression"] in seen_in_history)
                for proposal in ordered:
                    expression = proposal["expression"]
                    try:
                        candidate_complexity(expression)
                        definition = runtime.parse(expression, formula_fields, versions, categorical=categories)
                        if directions:
                            proposal["route"] = fundamental.classify(expression, directions, proposal.get("direction"), categories)
                        elif FINANCIAL_OPERATORS.keys() & definition.versions.keys():
                            raise ValueError("请启用基本面研究方向")
                        if input_plan["start"] and runtime.history(expression, definition.versions) > input_plan["warmup_bars"]:
                            raise ValueError("公式历史依赖超过任务预热预算")
                        if regularize:
                            review = patterns.review(expression, recalled, submitted)
                            if review["reason"]:
                                store.put("node", {"task_id": ident, "parent_id": root_node["id"], "round": number,
                                                   "expression": expression, "status": "duplicate",
                                                   "reason": review["reason"], "ast_review": review})
                                continue
                            submitted.append(expression)
                            proposal["ast_review"] = review
                    except (ValueError, KeyError, SyntaxError) as exc:
                        store.put("node", {"task_id": ident, "parent_id": root_node["id"], "round": number,
                                           "expression": expression, "status": "failed", "error": str(exc)})
                        continue
                    if definition.id in proposed:
                        continue
                    proposed.add(definition.id)
                    name = re.sub(r"[^\w]+", "", proposal["name"].strip().casefold()).replace("_", "")
                    shape = branch_signature(expression)
                    if directions:
                        route = proposal["route"]["direction"]
                        name, shape = (route, name), (route, shape)
                    deferred.append((name, shape, proposal, definition))
                if regularize:
                    deferred.sort(key=lambda row: -row[2]["ast_review"]["priority"])
                if directions:
                    deferred.sort(key=lambda row: order.index(row[2]["route"]["direction"]))
                    first = {}
                    for row in deferred:
                        first.setdefault(row[2]["route"]["direction"], row)
                    deferred[:] = list(first.values()) + [row for row in deferred if row not in first.values()]
                register_pending(number)

            def pause(arm, number, reason):
                active.remove(arm)
                paused[arm] = attempted + 2
                branch_event(arm, number, "paused", reason)

            def resume(arm, number, reason):
                active.add(arm)
                del paused[arm]
                bandit.arms[arm]["stall"] = 0
                branch_event(arm, number, "resumed", reason)

            def resume_cooled(number, allow_idle=False):
                for arm, ready_at in tuple(paused.items()):
                    if len(active) >= active_limit:
                        break
                    if queues[arm] and (attempted >= ready_at or allow_idle):
                        reason = "无其他可试方向，恢复暂停分支" if allow_idle else "冷却结束，仍有未试候选及训练预算"
                        resume(arm, number, reason)
                        if allow_idle:
                            break

            def make_room(number, priority):
                if deferred and len(active) >= active_limit:
                    empty = next((arm for arm in queues if arm in active and not queues[arm]), None)
                    if empty is None and (all(bandit.arms[a]["count"] for a in active)
                                          or any(priority((row[2], row[3])) for row in deferred)):
                        empty = lowest_priority(active)
                    if empty is not None:
                        pause(empty, number, "转向仍有待试候选的新方向")
                register_pending(number)

            def request_followup(focus, number, operators, references, summaries):
                guard()
                try:
                    response = llm.propose(idea, task["fields"], operator_context(followup=True), focus=focus,
                                           preferred_operators=new_versions if focus == "new_operator_trial" else ())
                except (ValueError, TypeError, KeyError, IndexError) as exc:
                    return str(exc)
                intake(response, number, operators, references, summaries)
                return None

            for number in range(1, rounds + 1):
                if attempted >= count:
                    break
                if learn and not task.get("rerun_of"):
                    recalled = patterns.recall(store, training_scope, dataset, config.mode, task["idea"])
                    # Keep UCB branch scores intact, only reorder pending work within each arm.
                    for arm, queue in queues.items():
                        queues[arm] = deque(sorted(queue, key=lambda item:
                            -patterns.review(item[0]["expression"], recalled, ())["priority"]))
                new_versions = {}
                if number > 1:
                    previous_round = store.get("round", f"{ident}:round:{number-1}")
                    for op_id in previous_round["operators"]:
                        op = store.get("operator", op_id)
                        new_versions[op["name"]] = op["version"]
                    versions.update(new_versions)
                store.put("round_snapshot", {"id": f"{ident}:round:{number}", "task_id": ident,
                                             "operator_versions": dict(versions), "rho": .7})

                memories, tested = [], Counter()
                operators, references, summaries = [], [], []
                exploration = {"supplemental": False, "reason": "本轮没有收到可发布的新语义"}
                if learn:
                    exploration["patterns"] = recalled
                carried_budget = per_round * number + min(extra, number) - attempted
                if number == 1:
                    intake(initial, number, operators, references, summaries)
                if new_versions and llm.calls < llm.max_calls:
                    error = request_followup("new_operator_trial", number, operators, references, summaries)
                    if error:
                        exploration["trial_error"] = error
                elif new_versions:
                    exploration["trial_error"] = "模型调用预算耗尽"

                def uses_new(item):
                    definition = item[1]
                    return any(definition.versions.get(name) == version and not tested[f"{name}@{version}"]
                               for name, version in new_versions.items())

                for _ in range(carried_budget):
                    guard()
                    tokens_before = llm.tokens
                    attempt_started = time.monotonic()
                    resume_cooled(number)
                    if directions and deferred and len(active) >= active_limit:
                        pending_route = deferred[0][2]["route"]["direction"]
                        occupied = sorted(arm for arm in active if attempts[arm_routes[arm]])
                        if not attempts[pending_route] and occupied:
                            pause(lowest_priority(occupied), number, "为未试基本面方向分配首次机会")
                    make_room(number, uses_new)
                    eligible = {arm for arm in active if queues[arm]}
                    if not eligible and llm.calls < llm.max_calls:
                        error = request_followup("ideation", number, operators, references, summaries)
                        if error:
                            exploration["followup_error"] = error
                        make_room(number, uses_new)
                        eligible = {arm for arm in active if queues[arm]}
                    if not eligible:
                        empty = next((arm for arm in queues if arm in active and not queues[arm]), None)
                        if empty is not None and len(active) >= active_limit and any(queues[arm] for arm in paused):
                            pause(empty, number, "保留待试候选的恢复机会")
                        resume_cooled(number, allow_idle=True)
                        eligible = {arm for arm in active if queues[arm]}
                    if not eligible:
                        break

                    eligible.update(a for a, ready in paused.items() if queues[a] and attempted >= ready)
                    priority = {arm for arm in eligible if any(uses_new(item) for item in queues[arm])}
                    reason = "按分支均分与探索项选择"
                    if not priority and new_versions:
                        next_arm = next((arm for arm in paused if any(uses_new(item) for item in queues[arm])), None)
                        if next_arm is not None:
                            if len(active) >= active_limit:
                                alternate = lowest_priority(active)
                                pause(alternate, number, "为新发布算子保留试算名额")
                            resume(next_arm, number, "已获得使用新算子的有效候选")
                            priority = {next_arm}
                    if directions:
                        for route in order:
                            untried = {arm for arm in eligible if arm_routes[arm] == route}
                            if not attempts[route] and untried:
                                eligible, priority = untried, set()
                                reason = "基本面方向首次探索"
                                break
                    name, scores = bandit.choose(priority or eligible)
                    if name in paused:
                        if len(active) >= active_limit:
                            pause(lowest_priority(active), number, "为调度优先级更高的分支腾出名额")
                        resume(name, number, "冷却后重新参与 UCB 选择")
                    if priority:
                        reason = "优先试算新发布算子"
                    elif scores[name] is None:
                        reason = "分支首次探索"
                    if directions:
                        attempts[arm_routes[name]] += 1
                    index = next((i for i, item in enumerate(queues[name]) if uses_new(item)), 0) if priority else 0
                    proposal, definition = queues[name][index]
                    del queues[name][index]
                    expression = proposal["expression"]
                    try:
                        record, quality, node_id = candidate(expression, name, parents[name], number,
                                                             proposal.get("parameter_variants"), economic_hypothesis(proposal),
                                                             proposal.get("route") if directions else None)
                        if record:
                            tested.update(operator_references(expression, record["operator_versions"]))
                            summary = f"{proposal['name']}: {expression}; {'training_score' if staged else 'training_abs_ic'}={quality:.6f}"
                        else:
                            quality, summary = None, f"{proposal['name']}: {expression}; unscored"
                        if not protocol:
                            summary += f"; admission={record['decision']['reason'] if record else 'duplicate'}"
                    except (ValueError, SyntaxError) as exc:
                        quality, summary = None, f"{proposal['name']}: {expression}; failed={str(exc)}"
                        failed = store.put("node", {"task_id": ident, "parent_id": parents[name], "branch_id": name,
                                           "round": number, "expression": expression, "status": "failed", "error": str(exc)})
                        node_id = failed["id"]
                    parents[name] = node_id
                    elapsed = time.monotonic() - attempt_started
                    tokens = llm.tokens - tokens_before
                    cost = (0 if directions else elapsed) + tokens / 1000
                    reward = bandit.observe(name, quality)
                    attempted += 1
                    store.put("schedule", {"task_id": ident, "round": number, "branch_id": name, "scores": scores,
                                            "reward": reward, "observed_cost": cost, "arms": bandit.arms.copy(),
                                            "direction": arm_routes.get(name),
                                            "calls": llm.calls, "tokens": llm.tokens, "node_id": node_id,
                                            ("training_score" if staged else "training_abs_ic"): quality, "cost_penalty": 0.,
                                            "branch_mean": reward, "selection_reason": reason,
                                            "attempt_seconds": elapsed, "attempt_tokens": tokens, "reward_version": 4})
                    branch_event(name, number, "continued", reason)
                    memories.append({"asset_class": dataset["asset_class"], "mode": config.mode,
                                     "purpose": "training" if protocol else "selection_test", **(training_scope or {}),
                                     "summary": summary, "dataset_version": dataset["version"],
                                     "node_id": node_id, "expression": expression, ("training_score" if staged else "training_abs_ic"): quality,
                                     "reward": reward})
                    if regularize:
                        node = store.get("node", node_id)
                        store.put("node", {**node, "ast_review": proposal["ast_review"]})
                        if learn:
                            memories[-1].update(dataset_id=dataset["id"], idea=task["idea"][:500],
                                                **patterns.distill(node, proposal, quality))
                    if (bandit.arms[name]["stall"] >= bandit.stall_limit and
                        (deferred or any(queues[arm] for arm in active if arm != name))):
                        pause(name, number, "连续训练试算未改善，转向其他候选")
                prepared, _, _ = prepare_operators(store, f"{ident}:round:{number}", operators, versions, references)
                if not prepared and not supplemental:
                    if number < rounds and attempted < count and llm.calls < llm.max_calls:
                        supplemental = True
                        exploration["supplemental"] = True
                        error = request_followup("operator_exploration", number, operators, references, summaries)
                        exploration["reason"] = error or "补充探索未产生可发布的新语义"
                    else:
                        exploration["reason"] = "无后续训练轮次或剩余预算不足"
                if new_versions:
                    exploration["trial_versions"] = {f"{name}@{version}": tested[f"{name}@{version}"]
                                                     for name, version in new_versions.items()}
                publish_round(store, ident, number, [] if industry_exploration else memories,
                              [] if industry_exploration else operators,
                              training_scope=training_scope,
                              operator_versions=versions, operator_references=[] if industry_exploration else references,
                              tested_operators={} if industry_exploration else dict(tested),
                              primitive_only=True, research_summary=summaries, operator_exploration=exploration)
            current = store.get("task", ident)
            if directions:
                current["direction_attempts"] = {key: {"count": attempts[key], "reason":
                    "已试算" if attempts[key] else "预算用尽" if attempted >= count else "缺少合格候选"}
                    for key in order}
            current.update(refined_hypothesis=task["refined_hypothesis"], llm_calls=llm.calls, llm_tokens=llm.tokens,
                           branch_states={arm: "paused" if arm in paused else "active" for arm in queues})
            store.put("task", current)
        else:
            if task["engine"] == "random":
                legacy = task.get("search_version") == 1
                operators = (LEGACY_RANDOM_OPERATORS,) if legacy else ()
                expressions = random_search(task["fields"], count, seed, task.get("depth", 3), *operators)
            elif task["engine"] == "gplearn":
                def genetic_candidates():
                    base, extra = divmod(count, len(training_periods))
                    for i, horizon in enumerate(training_periods):
                        quota = base + (i < extra)
                        if not quota:
                            break
                        guard()
                        target, _ = label_for(horizon)
                        target = target.loc[common]
                        candidates = list(genetic_search({k: v.loc[target.index] for k, v in formula_fields.items()},
                                                         target, quota, config.mode, seed + i,
                                                         task.get("population", 30), task.get("generations", 2)))
                        del target
                        yield from candidates
                expressions = genetic_candidates()
            else:
                expressions = alphaforge_search(task["fields"], score, values, count, seed,
                                                task.get("epochs", 10), trace=lambda trace: store.put("search_training", {"task_id": ident, **trace}))
            for expression in expressions:
                guard()
                candidate(expression)
        if staged:
            results = screening.finalize(library,results,train_prices,dataset,config,guard)
            store.put("task",{**store.get("task",ident),"phase":"complete"})
        elif protocol:
            if directions:
                ref_prices.attrs["financial_book"].last = None
            training_panels = None
            if protocol.version == 5:
                fields["_execution_quotes"] = execution_prices
                training_panels = input_plan, fields
            del fields, ref_prices, execution_prices, formula_fields, train_prices
            if task["engine"] != "minermaster":
                del expressions
            phase_task = store.get("task", ident)
            phase_task["phase"] = "training_selection" if training_panels else "validation"
            store.put("task", phase_task)
            results, selection_plan = validate_candidates(store, phase_task, dataset, drafts, guard,
                                                          training_panels=training_panels)
            current = store.get("task", ident)
            current["phase"] = "complete"
            if protocol.version < 5:
                current["validation_plan"] = selection_plan
            store.put("task", current)
        current = store.get("task", ident)
        memory_info = process.memory_info()
        current.update(status="completed", finished_at=time.time(), result_ids=results,
                       termination_reason="search_finished", elapsed_seconds=time.monotonic()-started,
                       peak_rss=max(peak_rss, getattr(memory_info, "peak_wset", memory_info.rss)))
        store.put("task", current)
    except BaseException as exc:
        current = store.get("task", ident)
        current.update(status="cancelled" if isinstance(exc, InterruptedError) else "failed", error=str(exc),
                       error_type=type(exc).__name__, finished_at=time.time())
        store.put("task", current)


class Coordinator:
    def __init__(self, store, concurrency=1, resource_pool=None):
        self.store, self.concurrency = store, concurrency
        self.resource_pool = resource_pool or ResourcePool()
        self.processes, self.lock = {}, threading.Lock()
        self.closed = False
        for task in store.list("task"):
            if task["status"] in ("running", "cancelling"):
                task.update(status="interrupted", error="本机服务上次退出，当前引擎无兼容检查点")
                store.put("task", task)
        self.thread = threading.Thread(target=self._monitor, daemon=True)
        self.thread.start()

    def submit(self, job):
        config, dataset = validate_job(self.store, job)
        if not job.get("rerun_of") and (stock_universe := universe_version(self.store, dataset)):
            job = {**job, "stock_universe": stock_universe}
        if job.get("auxiliary_sources"):
            job = {**job, "auxiliary_sources": [source for _, source in sources_for(self.store, job, dataset)]}
        default_memory = self.resource_pool.available_limit_mb()
        memory = job.get("memory_mb", default_memory)
        if memory > self.resource_pool.limit_mb:
            raise ValueError("研究任务的内存请求超过本机共享额度")
        if memory < 128:
            raise ValueError("当前可用于研究的内存不足 128 MiB")
        task = {"memory_mb": default_memory, **job, "evaluation": asdict(config), "status": "queued", "created_at": time.time(), "completed_candidates": 0,
                "dataset_version": dataset["version"], "seed": job.get("seed", 0), "result_ids": [],
                "operator_versions": job["operator_versions"] if "operator_versions" in job else {
                    op["name"]: op["version"] for op in reversed(self.store.list("operator"))
                    if op["status"] == "verified" and ((job.get("research") or {}).get("version", 2) < 4 or op.get("kernel"))}}
        task["memory_policy"] = "fixed" if "memory_mb" in job else "auto"
        if task["engine"] == "minermaster":
            task["hypothesis_version"] = 2
        if task["engine"] == "random":
            task.setdefault("search_version", 2)
        if task.get("research") is not None:
            task["research"] = asdict(ResearchProtocol(**task["research"]))
        with self.store.connect(immediate=True) as db:
            for ident in dataset_inputs(job):
                self.store.get("dataset", ident, db)
            return self.store.put("task", task, db)

    def cancel(self, ident):
        with self.store.connect(immediate=True) as db:
            task = self.store.get("task", ident, db)
            if task["status"] in ("queued", "running"):
                self.store.put("cancellation", {"id": ident, "requested_at": time.time()}, db)
                task["status"] = "cancelled" if task["status"] == "queued" else "cancelling"
                task.pop("queue_reason", None)
                self.store.put("task", task, db)
            return task

    def _monitor(self):
        while not self.closed:
            with self.lock:
                for ident, (process, start) in list(self.processes.items()):
                    task = self.store.get("task", ident)
                    stop_reason = None
                    cancelled = any(r["id"] == ident for r in self.store.list("cancellation"))
                    if (cancelled or task["status"] == "cancelling") and task["status"] not in ("completed", "failed", "cancelled"):
                        stop_reason = "cancelled"
                    elif time.monotonic() - start > task.get("time_budget", 300):
                        stop_reason = "time_budget_exhausted"
                    elif process.is_alive():
                        try:
                            if process_tree_rss(process.pid) > task.get("memory_mb", 2048)*1024**2:
                                stop_reason = "memory_budget_exhausted"
                        except psutil.NoSuchProcess:
                            pass
                    if stop_reason and process.is_alive():
                        stop_process_tree(process.pid)
                        process.join(timeout=3)
                        task.update(status="cancelled" if stop_reason == "cancelled" else "failed", error=stop_reason)
                        self.store.put("task", task)
                    if not process.is_alive():
                        process.join()
                        latest = self.store.get("task", ident)
                        if latest["status"] == "running":
                            latest.update(status="interrupted", error=f"工作进程退出: {process.exitcode}")
                            self.store.put("task", latest)
                        del self.processes[ident]
                        self.resource_pool.release(ident)
                queued = [t for t in self.store.list("task") if t["status"] == "queued"]
                for task in reversed(queued):
                    if task["id"] in self.processes:
                        continue
                    if len(self.processes) >= self.concurrency:
                        self._update_queued(task["id"], queue_reason="等待正在运行的挖掘任务结束")
                        continue
                    policy = task.get("memory_policy", "legacy")
                    requested = self.resource_pool.limit_mb if policy == "auto" else task.get("memory_mb", 2048)
                    try:
                        memory = self.resource_pool.allocate(task["id"], "research", requested, fixed=policy == "fixed")
                        if memory is None:
                            reason = (f"等待内存 · 固定请求 {requested} MiB" if policy == "fixed"
                                      else "等待可用内存或共享资源")
                            self._update_queued(task["id"], queue_reason=reason)
                            continue
                    except ValueError as exc:
                        self._update_queued(task["id"], status="failed", error=str(exc), queue_reason=None)
                        continue
                    if not self._update_queued(task["id"], memory_mb=memory, queue_reason=None):
                        self.resource_pool.release(task["id"])
                        continue
                    process = mp.get_context("spawn").Process(target=run_job, args=(str(self.store.root), task["id"]))
                    try:
                        process.start()
                    except OSError as exc:
                        self.resource_pool.release(task["id"])
                        self._update_queued(task["id"], status="failed", error=str(exc))
                        continue
                    self.processes[task["id"]] = (process, time.monotonic())
            time.sleep(.25)

    def _update_queued(self, ident, **changes):
        with self.store.connect(immediate=True) as db:
            task = self.store.get("task", ident, db)
            if task["status"] != "queued":
                return False
            if any(task.get(key) != value for key, value in changes.items()):
                self.store.put("task", {**task, **changes}, db)
            return True

    def close(self):
        self.closed = True
        self.thread.join(timeout=3)
        with self.lock:
            for ident, (process, _) in self.processes.items():
                if process.is_alive():
                    stop_process_tree(process.pid)
                    process.join(timeout=3)
                task = self.store.get("task", ident)
                self.resource_pool.release(ident)
                if task["status"] not in ("completed", "failed", "cancelled"):
                    task.update(status="interrupted", error="服务退出")
                    self.store.put("task", task)
