"""Transactional factor admission; rho is deliberately not a mutable policy."""
import json
import os
from operator import gt, lt

import numpy as np
import pandas as pd

from .evaluation import clean_signal, correlation, finite, utc
from .store import uid

RHO = 0.7
MIN_ABS_IC = 0.015
PERFORMANCE_GATES = (
    ("sharpe", ">", 0.75, gt),
    ("calmar", ">", 1.0, gt),
    ("winning_rate", ">", 0.50, gt),
    ("max_dd", "<", 0.30, lt),
)


class FactorLibrary:
    def __init__(self, store):
        self.store = store

    def archive(self, definition, values, report, task_id, dataset, *, input_plan=None, node=None):
        self._check_report(report)
        config = report["config"]
        mask = (values.index >= utc(config["test_start"])) & (values.index <= utc(config["test_end"]))
        test_values = clean_signal(values.loc[mask])
        ident = uid()
        directory = self.store.path(f"artifacts/{task_id}/{ident}")
        directory.mkdir(parents=True)
        test_values.to_parquet(directory / "factor.parquet", compression="zstd")
        symbols = sorted(map(str, test_values.columns))
        source_plan = {}
        if input_plan and "input_fingerprint" in input_plan:
            source_plan = {key: input_plan[key] for key in ("input_fingerprint", "auxiliary_sources", "start", "warmup_bars")}
        pool_info = {"dataset_id": dataset["id"], "dataset_version": dataset["version"], "evaluation": config, "symbols": symbols}
        if report.get("purpose") in {"validation", "training"}:
            pool_info.update(label_version=report["label_version"], input_start=input_plan.get("start") if input_plan else None)
        if source_plan:
            pool_info["input_fingerprint"] = source_plan["input_fingerprint"]
        from .industry import exploratory
        exploration = exploratory(source_plan.get("auxiliary_sources", []))
        pool = self.store.cache_key(pool_info)
        provenance = {"source_node_id": node["id"]} if node else {}
        if node and node.get("economic_hypothesis"):
            provenance.update(economic_hypothesis=node["economic_hypothesis"], proposed_expression=node["expression"])
        return self.store.put("factor", {"id": ident, "formula_id": definition.id, "expression": definition.expression,
                                          "fields": definition.fields, "operator_versions": definition.versions,
                                          "task_id": task_id, "dataset_id": dataset["id"], "dataset_version": dataset["version"],
                                          "asset_class": dataset["asset_class"], "mode": config["mode"], "pool": pool,
                                          "symbols": symbols,
                                          **provenance,
                                          **({"exploratory_industry": True} if exploration else {}),
                                          **({"source_plan": source_plan} if source_plan else {}),
                                          "price_semantics": dataset.get("price_semantics", "trade_bar"),
                                          "status": "candidate", "report": report,
                                          "values_path": str((directory / "factor.parquet").relative_to(self.store.root))})

    def _values(self, factor):
        return pd.read_parquet(self.store.path(factor["values_path"]))

    def record_test_evidence(self, factor, frozen, values, report, plan):
        if factor.get("exploratory_industry"):
            raise ValueError("历史行业快照探索不能生成正式准入证据")
        if report["purpose"] != "admission_test" or frozen["id"] != factor.get("freeze_id"):
            raise ValueError("准入需要匹配的冻结测试证据")
        config = report["config"]
        start, end = utc(config["test_start"]), utc(config["test_end"])
        values = clean_signal(values.loc[(values.index >= start) & (values.index <= end)])
        relative = f"artifacts/{factor['task_id']}/{factor['id']}/admission-test-v1.parquet"
        target = self.store.path(relative)
        temp = target.with_suffix(f".{uid()}.tmp")
        try:
            values.to_parquet(temp, compression="zstd")
            os.replace(temp, target)
        finally:
            temp.unlink(missing_ok=True)
        contract = {key: val for key, val in config.items() if key not in ("train_end", "validation_start", "validation_end")}
        pool = self.store.cache_key({"purpose": "admission_test_v1", "labels": report["label_version"], "config": contract,
                                     "dataset": factor["dataset_id"], "version": factor["dataset_version"],
                                     "input": plan.get("input_fingerprint"), "start": frozen["task"]["input_start"],
                                     "symbols": sorted(map(str, values.columns))})
        return {"values_path": relative, "pool": pool}

    @staticmethod
    def _check_report(report):
        expected = "validation" if report.get("label_version") == 2 else "selection_test"
        if report.get("label_version") == 2 and report.get("config", {}).get("training_sample"):
            expected = "training"
        if report.get("purpose") != expected:
            raise ValueError("独立测试或保留报告不得准入")

    def similarity(self, a, b, config):
        a, b = a.align(b, join="inner", axis=None)
        if config.get("correlation_aggregation") == "pooled":
            coefficient = correlation(a.stack(), b.stack(), "spearman", config["min_samples"])
            return abs(coefficient) if coefficient is not None else None
        if config["mode"] == "cross_sectional":
            correlations = [correlation(a.loc[t], b.loc[t], "spearman", config["min_samples"]) for t in a.index]
        else:
            correlations = [correlation(a[c], b[c], "spearman", config["min_samples"]) for c in a]
        valid = [x for x in correlations if x is not None]
        if not valid:
            return None
        return abs(float(np.mean(valid)))

    def _correlation_records(self):
        with self.store.connect() as db:
            db.execute("BEGIN")
            factors = list(db.execute("""
                SELECT id, json_extract(body,'$.expression'), json_extract(body,'$.admission_mode'),
                       json_extract(body,'$.freeze_id'), json_extract(body,'$.pool'),
                       json_extract(body,'$.values_path'), json_extract(body,'$.report.config'),
                       json_extract(body,'$.report.purpose')
                FROM records WHERE kind='factor' AND json_extract(body,'$.status')='active'
                ORDER BY id
            """))
            tests = {key: (pool, path, config, purpose) for key, pool, path, config, purpose in db.execute("""
                SELECT id, json_extract(body,'$.evidence.pool'), json_extract(body,'$.evidence.values_path'),
                       json_extract(body,'$.report.config'), json_extract(body,'$.report.purpose')
                FROM records WHERE kind IN ('holdout_report','admission_backfill')
                AND json_extract(body,'$.report.purpose')='admission_test'
                AND json_extract(body,'$.evidence.pool') IS NOT NULL
            """)}

        return factors, tests

    def correlation_block(self, snapshot, row, col, size, anchor):
        from .similarity_view import block
        factors, tests = self._correlation_records()
        records = []
        for key, expression, mode, freeze, pool, path, config, purpose in factors:
            test = tests.get(freeze) or tests.get(key)
            if test:
                pool, path, config, purpose = test
            elif mode == "test":
                pool = path = None
            records.append(dict(id=key, expression=expression, pool=pool, purpose=purpose,
                                path=path, config=config, freeze=freeze))
        records.sort(key=lambda f: (str(f["purpose"]), str(f["pool"]), f["id"]))

        def compare(a, b):
            if not a["pool"] or (a["purpose"], a["pool"]) != (b["purpose"], b["pool"]):
                return None
            if not a["path"] or not b["path"] or not a["config"]:
                return None
            try:
                x = self._values({"values_path": a["path"]})
                y = x if a is b else self._values({"values_path": b["path"]})
                return self.similarity(x, y, json.loads(a["config"]))
            except (OSError, ValueError, KeyError, TypeError):
                return None

        return block(records, compare, snapshot, row, col, size, anchor)

    def correlation_matrix(self, ident):
        factors, tests = self._correlation_records()
        origin = next((factor for factor in factors if factor[0] == ident), None)
        if origin is None:
            self.store.get("factor", ident)
            raise ValueError("相关性矩阵仅适用于已入库因子")
        target_test = tests.get(origin[3]) or tests.get(ident)
        use_test = origin[2] == "test" or target_test is not None
        target = target_test if use_test else origin[4:]
        if target is None:
            return {"factors": [], "matrix": [], "purpose": "admission_test"}
        pool, _, raw_config, purpose = target
        config = json.loads(raw_config)
        cohort, paths = [], []
        for key, expression, mode, freeze_id, factor_pool, path, *_ in factors:
            evidence = (tests.get(freeze_id) or tests.get(key)) if use_test else (
                (factor_pool, path) if mode != "test" else None)
            if evidence and evidence[0] == pool:
                cohort.append({"id": key, "expression": expression})
                paths.append(evidence[1])

        def load(path):
            if path:
                try:
                    return self._values({"values_path": path})
                except (OSError, ValueError):
                    return None
            return None

        matrix = [[None] * len(paths) for _ in paths]
        for i, path in enumerate(paths):
            a = load(path)
            if a is None:
                continue
            matrix[i][i] = self.similarity(a, a, config)
            for j in range(i + 1, len(paths)):
                b = load(paths[j])
                if b is not None:
                    matrix[i][j] = matrix[j][i] = self.similarity(a, b, config)
                del b
            del a
        return {"factors": cohort, "matrix": matrix, "purpose": purpose, "pool": pool,
                "start": config["test_start"], "end": config["test_end"],
                "aggregation": config.get("correlation_aggregation"), "mode": config["mode"]}

    def admit(self, ident):
        with self.store.connect(immediate=True) as db:
            new = self.store.get("factor", ident, db)
            if new.get("pending_snapshot") and not new.get("exploratory_industry"):
                raise ValueError("等待训练候选批次冻结")
            if new.get("exploratory_industry"):
                return self.store.put("factor", {**new, "status": "rejected", "decision": {
                    "accepted": False, "reason": "exploratory_industry"}}, db)
            if new["status"] in ("active", "superseded") or (new.get("admission_mode") == "test" and new.get("decision")):
                return new
            uses_test = new.get("admission_mode") == "test"
            candidate = new
            if uses_test:
                saved = self.store.find("holdout_report", new["freeze_id"], db)
                if not saved or saved.get("factor_id") != ident or saved["report"]["purpose"] != "admission_test" or not saved.get("evidence"):
                    raise ValueError("等待冻结测试准入证据")
                if not self.store.path(saved["evidence"]["values_path"]).is_file():
                    raise ValueError("冻结测试因子值缺失，请重新生成证据")
                candidate = {**new, **saved["evidence"], "report": saved["report"]}
            else:
                self._check_report(candidate["report"])
            report, config = candidate["report"], candidate["report"]["config"]
            active = []
            for factor in self.store.list("factor", db):
                if factor["status"] != "active":
                    continue
                if uses_test:
                    evidence = self.store.find("holdout_report", factor.get("freeze_id"), db) if factor.get("freeze_id") else None
                    backfill = self.store.find("admission_backfill", factor["id"], db)
                    evidence = evidence if evidence and evidence.get("evidence") and evidence["report"]["purpose"] == "admission_test" else backfill
                    if not evidence:
                        continue
                    factor = {**factor, **evidence["evidence"], "report": evidence["report"]}
                if (uses_test and "screening" in new["report"]):
                    if (factor["dataset_id"] == new["dataset_id"] and factor["dataset_version"] == new["dataset_version"]
                            and factor["mode"] == new["mode"]):
                        active.append(factor)
                elif factor["pool"] == candidate["pool"]:
                    active.append(factor)
            revision = int(db.execute("SELECT value FROM metadata WHERE key='library_revision'").fetchone()[0])
            checks = dict.fromkeys(("ic", "correlation", "fitness"), "not_run")
            performance = {}
            staged = uses_test and "screening" in new["report"]
            gates = (("sharpe",">",.5,gt), ("calmar",">",.75,gt), ("max_dd","<",.30,lt),
                     ("icir",">",.1,gt), ("rank_ic",">",0.,gt), ("rank_icir",">",0.,gt)) if staged else PERFORMANCE_GATES
            for key, symbol, limit, compare in gates:
                value = finite(report.get("strategy", {}).get(key))
                if staged and key in ("icir","rank_ic","rank_icir"):
                    raw = finite(report.get(key))
                    value = None if raw is None else raw * config["direction"]
                performance[key] = {"value": value, "operator": symbol, "threshold": limit,
                                    "status": "passed" if value is not None and compare(value, limit) else "failed"}
            decision = {"rho": RHO, "rule_version": "5", "library_revision": revision,
                        "pool_snapshot": [f["id"] for f in active], "ic_method": "pearson",
                        "correlation_method": "absolute_spearman", "correlations": {}, "fitness": {},
                        "checks": checks, "performance": performance, "cost_mode": config["cost_mode"],
                        "position_mode": config.get("position_mode", "long_short"),
                        "ic_threshold": MIN_ABS_IC, "ic_threshold_source": "fixed"}
            if staged:
                decision.update(rho=.6, rule_version="6", ic_threshold=.02, ic_operator=">=")
            if uses_test:
                decision.update(evidence_id=new["freeze_id"], purpose="admission_test",
                                test_start=config["test_start"], test_end=config["test_end"])
            passed = all(item["status"] == "passed" for item in performance.values())
            current_ic = finite(report.get("ic"))
            decision["ic"] = current_ic
            reason = None
            conflicts = []
            if not passed:
                reason = "performance_thresholds"
                if not active:
                    checks.update(correlation="not_applicable", fitness="not_applicable")
            elif current_ic is None:
                checks["ic"] = "failed"
                reason = "invalid_ic"
            elif (abs(current_ic) < .02 if staged else abs(current_ic) <= MIN_ABS_IC):
                checks["ic"] = "failed"
                reason = "ic_below_threshold"
            elif active:
                checks["ic"] = "passed"
                values = self._values(candidate)
                for old in active:
                    similarity = self.similarity(values, self._values(old), config)
                    decision["correlations"][old["id"]] = similarity
                    if similarity is None:
                        reason = "undefined_correlation"
                        break
                    if similarity > decision["rho"]:
                        conflicts.append(old)
                checks["correlation"] = "failed" if reason else "conflict" if conflicts else "passed"
                if staged and conflicts and not reason:
                    reason = "test_correlation"
                    checks.update(correlation="failed",fitness="not_applicable")
                elif not reason and conflicts:
                    new_fit = finite(report.get("strategy", {}).get("fitness"))
                    old_fits = [finite(f["report"].get("strategy", {}).get("fitness")) for f in conflicts]
                    decision["fitness"] = {"new": new_fit, "old": {f["id"]: v for f, v in zip(conflicts, old_fits)}}
                    if new_fit is None or any(v is None for v in old_fits):
                        reason = "invalid_fitness"
                    elif not all(new_fit > v for v in old_fits):
                        reason = "fitness_not_above_all_conflicts"
                    checks["fitness"] = "failed" if reason else "passed"
                    if not reason:
                        checks["correlation"] = "resolved"
                elif not reason:
                    checks["fitness"] = "not_applicable"
            else:
                checks.update(ic="passed", correlation="not_applicable", fitness="not_applicable")
            decision.update(accepted=reason is None, reason=reason or ("replaced_conflicts" if conflicts else "accepted"),
                            conflicts=[f["id"] for f in conflicts])
            if reason is None:
                for old in conflicts:
                    original = self.store.get("factor", old["id"], db)
                    self.store.put("factor", {**original, "status": "superseded", "replaced_by": ident}, db)
                new.update(status="active", replaces=[f["id"] for f in conflicts])
                db.execute("UPDATE metadata SET value=? WHERE key='library_revision'", (str(revision + 1),))
            else:
                new["status"] = "rejected"
            new["decision"] = decision
            self.store.put("factor", new, db)
            self.store.put("admission", {"factor_id": ident, **decision}, db)
            return new
