"""Inspectable UCB branch allocation and atomic end-of-round learning."""
import math
import re
import ast
import hashlib
import json

from .formula import BUILTINS, INFIX, Runtime
from .primitives import primitive_name, primitive_signature, primitive_spec


class Bandit:
    def __init__(self, arms, exploration=1.4, stall_limit=3, stall_penalty=.5):
        if exploration <= 0 or stall_limit < 1 or not 0 < stall_penalty <= 1:
            raise ValueError("老虎机配置无效")
        self.arms = {}
        for name in arms:
            self.register(name)
        self.exploration, self.stall_limit, self.stall_penalty = exploration, stall_limit, stall_penalty

    def register(self, name):
        if name in self.arms:
            raise ValueError("分支已登记")
        self.arms[name] = {"count": 0, "scored": 0, "reward": 0., "mean": None, "stall": 0, "best": 0}

    def priority(self, name, total):
        arm = self.arms[name]
        if not arm["count"]:
            return math.inf
        mean = arm["mean"] or 0.
        penalty = self.stall_penalty if arm["stall"] >= self.stall_limit else 1.
        exploitation = mean * penalty if mean >= 0 else mean / penalty
        return exploitation + self.exploration * math.sqrt(math.log(total + 1) / arm["count"])

    def choose(self, eligible=None):
        total = sum(a["count"] for a in self.arms.values())
        scores = {}
        for name, arm in self.arms.items():
            if eligible is not None and name not in eligible:
                continue
            scores[name] = self.priority(name, total)
        chosen = max(scores, key=scores.get)
        return chosen, {k: None if math.isinf(v) else v for k, v in scores.items()}

    @staticmethod
    def cost_penalty(cost, cost_weight):
        cost = max(0., cost)
        return cost_weight * (cost / (cost + 30.))

    def observe(self, name, quality, cost=0, cost_weight=.01):
        arm = self.arms[name]
        arm["count"] += 1
        if quality is None or not math.isfinite(quality):
            arm["stall"] += 1
        else:
            arm["scored"] += 1
            arm["reward"] += quality
            arm["mean"] = arm["reward"] / arm["scored"]
            arm["stall"] = 0 if quality > arm["best"] else arm["stall"] + 1
            arm["best"] = max(quality, arm["best"])
        return arm["mean"]


def branch_signature(expression):
    """Group window and coefficient variants without conflating different inputs."""
    def shape(node):
        if isinstance(node, ast.Constant):
            return ("number",)
        if isinstance(node, ast.Name):
            return ("field", node.id)
        if isinstance(node, ast.BinOp):
            return (INFIX[type(node.op)], shape(node.left), shape(node.right))
        if isinstance(node, ast.UnaryOp):
            return ("neg", shape(node.operand)) if isinstance(node.op, ast.USub) else shape(node.operand)
        return (node.func.id, *(shape(arg) for arg in node.args))
    return shape(ast.parse(expression, mode="eval").body)


def compatible_training_scope(prior, current):
    from .evaluation import utc
    if not prior or not prior.get("lineage") or not prior.get("start") or not prior.get("end"):
        return False
    try:
        return (not set(prior["lineage"]).intersection(current["lineage"]) or
                utc(prior["end"]) <= utc(current["end"]))
    except (TypeError, ValueError):
        return False


def training_operator_versions(store, versions, scope):
    from .formula import BUILTINS
    approved = {}

    def allowed(name, version, active):
        if name in BUILTINS:
            return True
        key = f"{name}@{version}"
        if key in active:
            return False
        operator = store.find("operator", key)
        if not operator or operator["status"] != "verified":
            return False
        origin = operator.get("training_scope")
        if ((origin is not None or ":round:" in version) and not compatible_training_scope(origin, scope)):
            return False
        return all(allowed(n, v, active | {key}) for n, v in operator.get("dependencies", {}).items())

    for name, version in versions.items():
        if allowed(name, version, set()):
            approved[name] = version
    return approved


def retrieve_memory(store, idea, asset_class, mode, limit=8, *, training_scope=None):
    def terms(text):
        words = set(re.findall(r"\w+", text.lower()))
        words.update(text[i:i+2] for i in range(max(0, len(text)-1)))
        return words
    query = terms(idea)
    records = [r for r in store.list("memory") if r.get("asset_class") == asset_class and r.get("mode") == mode and r.get("purpose") != "report_only"]
    if training_scope is not None:
        records = [r for r in records if r.get("purpose") == "training" and compatible_training_scope(r, training_scope)]
    return sorted(records, key=lambda r: len(query & terms(r.get("summary", ""))), reverse=True)[:limit]


def retrieve_operator_memory(store, scope, versions):
    if scope is None:
        return []
    available = {f"{name}@1" for name in BUILTINS} | {f"{n}@{v}" for n, v in versions.items()}
    records = []
    for record in store.list("operator_memory"):
        if compatible_training_scope(record.get("training_scope"), scope):
            used = {key: count for key, count in record["tested"].items() if key in available}
            referenced = [key for key in record["referenced"] if key in available]
            published = [key for key in record["published"] if key in available]
            if used or referenced or published:
                records.append({"tested": used, "referenced": referenced, "published": published})
            if len(records) == 8:
                break
    return records


def prepare_operators(store, ident, operator_candidates, versions, operator_references=(), primitive_only=True):
    runtime = Runtime(store)
    existing = {**{name: "1" for name in BUILTINS}, **versions}
    known_ids = {f"{name}@{version}" for name, version in existing.items()}
    registered = {row["name"]: row for row in store.list("operator")}
    prepared, rejected, reused = {}, [], set()
    for candidate, reference_only in [*((item, True) for item in operator_references),
                                      *((item, False) for item in operator_candidates)]:
        name = candidate if isinstance(candidate, str) else candidate.get("name") if isinstance(candidate, dict) else None
        try:
            if not isinstance(name, str):
                raise ValueError("算子名称无效")
            if reference_only and isinstance(candidate, dict) and candidate.get("version") is not None:
                name = f"{name}@{candidate['version']}"
            if not reference_only and isinstance(candidate, dict) and candidate.get("kernel") == name:
                kernel = name
                rule = primitive_spec(kernel, candidate.get("rule"))
                name = primitive_name(kernel, rule)
                occupied = prepared.get(name) or registered.get(name)
                if name in BUILTINS or (occupied and primitive_signature(occupied) !=
                                         primitive_signature({"kernel": kernel, "rule": rule})):
                    identity = json.dumps([kernel, rule], sort_keys=True)
                    name += "_" + hashlib.sha256(identity.encode()).hexdigest()[:6]
            if name in existing or name in known_ids:
                reused.add(f"{name}@{existing[name]}" if name in existing else name)
                continue
            if reference_only or isinstance(candidate, str):
                raise ValueError("引用的算子版本不在本轮目录")
            if name in prepared:
                raise ValueError("本轮重复提议同名算子")
            params = candidate.get("params", ["x"])
            if not isinstance(params, (tuple, list)):
                raise ValueError("新算子的 params 必须是参数列表")
            # Validate off-store; publication happens with memory and manifest in one transaction.
            if primitive_only or "kernel" in candidate:
                if "kernel" not in candidate:
                    raise ValueError("组合公式保留在研究记录，基础算子须声明计算核")
                if name in registered:
                    raise ValueError("基础算子名称已登记")
                record = runtime.primitive(name, candidate["kernel"], ident, max_window=candidate.get("max_window", 252),
                                           rule=candidate.get("rule"))
                if any(primitive_signature(op) == primitive_signature(record) for op in prepared.values()):
                    raise ValueError("本轮已有同语义基础算子")
                if record["kernel"] == "rolling_transition_rate":
                    rule = record["rule"]
                    if any(op.get("kernel") == record["kernel"] and
                           all(op["rule"][k] == rule[k] for k in ("event", "after"))
                           for op in prepared.values()):
                        raise ValueError("同轮同条件仅改变 lag，保留一个基础算子")
            else:
                record = runtime.register(name, candidate["expression"], params, version=ident, publish=True,
                                          persist=False, versions=versions)
            prepared[name] = record
        except (ValueError, KeyError, SyntaxError, TypeError, AttributeError) as exc:
            rejected.append({"name": name, "reason": str(exc)})
    return prepared, rejected, reused


def publish_round(store, task_id, number, memories, operator_candidates, *, training_scope=None,
                  operator_versions=None, operator_references=(), tested_operators=None,
                  primitive_only=False, research_summary=None, operator_exploration=None):
    ident = f"{task_id}:round:{number}"
    prior = store.find("round", ident)
    if prior:
        return prior
    prepared, rejected, reused = prepare_operators(store, ident, operator_candidates, operator_versions or {},
                                                   operator_references, primitive_only)
    for record in prepared.values():
        record["publication"] = {"source": "minermaster", "task_id": task_id, "round": number}
        if training_scope:
            record["training_scope"] = training_scope
    for memory in memories:
        if memory.get("purpose") == "report_only":
            raise ValueError("独立保留报告不能发布为研究记忆")
    with store.connect(immediate=True) as db:
        try:
            return store.get("round", ident, db)
        except KeyError:
            pass
        for i, memory in enumerate(memories):
            saved = store.put("memory", {**memory, "id": f"{ident}:memory:{i}", "task_id": task_id, "round_id": ident}, db)
            if memory.get("pattern"):
                node = store.get("node", memory["node_id"], db)
                store.put("node", {**node, "memory_id": saved["id"]}, db)
        proposals = []
        for item in research_summary or []:
            expressions = item.get("expressions", [])
            proposals.append({**item, "node_ids": [row["node_id"] for row in memories
                                                   if row.get("expression") in expressions and row.get("node_id")]})
        summary = store.put("research_summary", {"id": ident, "task_id": task_id, "round_id": ident,
                            "training_scope": training_scope, "status": "available" if research_summary else "missing",
                            "proposals": proposals}, db)
        existing_ops = [op for op in store.list("operator", db) if op.get("kernel")]
        existing_kernels = {primitive_signature(op) for op in existing_ops}
        existing_names = {op["name"] for op in existing_ops}
        published = []
        for op in prepared.values():
            signature = primitive_signature(op)
            name = op["name"]
            if op.get("kernel") and (signature in existing_kernels or name in existing_names):
                rejected.append({"name": op["name"], "reason": "基础算子语义已登记"})
                continue
            store.put("operator", op, db)
            if op.get("kernel"):
                existing_kernels.add(signature)
                existing_names.add(name)
            published.append(op["id"])
        operator_memory = store.put("operator_memory", {
            "id": ident, "task_id": task_id, "round": number, "training_scope": training_scope,
            "tested": tested_operators or {}, "referenced": sorted(reused), "published": published,
        }, db)
        return store.put("round", {"id": ident, "task_id": task_id, "number": number, "status": "published", "rho": .7,
                                    "operators": published, "rejected_operators": rejected, "operator_memory": operator_memory,
                                    "research_summary": summary,
                                    **({"operator_exploration": {**operator_exploration,
                                         "proposals": [item.get("name") if isinstance(item, dict) else item
                                                       for item in operator_candidates if isinstance(item, (dict, str))],
                                         "outcome": "published" if published else "no_new_operator",
                                         **({"reason": None} if published else {})}}
                                       if operator_exploration is not None else {}),
                                    "memory_count": len(memories)}, db)
