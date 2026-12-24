"""Local training patterns. Never include test decisions in this module."""
from collections import Counter
from functools import lru_cache

from .research import branch_signature
from .evaluation import utc

THRESHOLD = .85


@lru_cache(maxsize=4096)
def structure(expression):
    """Count rooted subtrees, preserving multiplicity, fields and operand order."""
    counts = Counter()
    def visit(tree):
        name, *args = tree
        if name in ("field", "number"):
            counts[tree] += 1
            return tree
        children = [visit(a) for a in args]
        if name in ("add", "mul", "minimum", "maximum"):
            children.sort()
        node = (name, *children)
        counts[node] += 1
        return node
    tree = branch_signature(expression)
    while tree[0] == "neg":
        tree = tree[1]
    root = visit(tree)
    return root, counts


def similarity(left, right):
    a, b = structure(left)[1], structure(right)[1]
    # Count a literal only through its parent. Shared numbers alone are not evidence.
    a, b = a.copy(), b.copy()
    a.pop(("number",), None)
    b.pop(("number",), None)
    if not a or not b:
        return float(a == b)
    return 2 * sum((a & b).values()) / (sum(a.values()) + sum(b.values()))


def complexity(expression):
    root, counts = structure(expression)
    def depth(node):
        if node[0] in ("field", "number"):
            return 0
        return 1 + max(map(depth, node[1:]), default=0)
    numbers = counts[("number",)]
    height = depth(root)
    if height > 6 or numbers > 4:
        raise ValueError("公式正则化限制为 6 层运算和 4 个数值参数")
    return {"depth": height, "parameters": numbers, "size": sum(counts.values())}


def recall(store, scope, dataset, mode, idea, limit=16):
    """Merge repeated observations after filtering by dataset and training cutoff."""
    groups = {}
    for row in store.list("memory"):
        # Older workers recorded this archive KeyError as a failed financial hypothesis.
        if row.get("lesson") == "'auxiliary_sources'":
            continue
        if (row.get("purpose") != "training" or not row.get("pattern")
                or row.get("dataset_id") != dataset["id"] or row.get("dataset_version") != dataset["version"]
                or row.get("mode") != mode or not row.get("end") or utc(row["end"]) > utc(scope["end"])
                or not set(row.get("lineage", ())).intersection(scope["lineage"])):
            continue
        key = structure(row["expression"])[0]
        group = groups.setdefault(key, dict(expression=row["expression"], outcomes=Counter(),
                                             idea=row.get("idea", ""), lesson=row.get("lesson", ""),
                                             mechanism=row.get("mechanism", ""), same_period=False))
        if (row["pattern"] == "success" and row["start"] == scope["start"]
                and utc(row["end"]) == utc(scope["end"])):
            group["same_period"] = True
        group["outcomes"][row["pattern"]] += 1
    def terms(s):
        return set(s[i:i+2] for i in range(len(s)-1))
    query = terms(idea)
    def relevance(group):
        return len(query & terms(group["idea"])), sum(group["outcomes"].values())
    return sorted(groups.values(), key=relevance, reverse=True)[:limit]


def review(expression, patterns, submitted):
    info = complexity(expression)
    nearest, matched = 0., None
    for other in submitted:
        value = similarity(expression, other)
        if value > nearest:
            nearest, matched = value, other
    prior, blocked = 0., None
    for row in patterns:
        value = similarity(expression, row["expression"])
        outcomes = row["outcomes"]
        positive = outcomes.get("success", 0) + .5 * outcomes.get("promising", 0)
        negative = outcomes.get("failure", 0) + outcomes.get("redundant", 0)
        if value >= THRESHOLD and row.get("same_period"):
            blocked = "同训练区间已有相似成功结构"
        elif value >= THRESHOLD and negative > positive and (negative >= 2 or outcomes.get("redundant")):
            blocked = "历史高相关或反复失败"
        if blocked:
            matched = row["expression"]
            break
        if .25 <= value < THRESHOLD:
            prior += value * (positive-negative) / (1+positive+negative)
        elif value >= THRESHOLD:
            prior -= 1
    info.update(similarity=value if blocked else nearest, matched=matched,
                reason=blocked or ("同批或跨轮 AST 重复" if nearest >= THRESHOLD else None),
                priority=prior - .01 * info["size"] - .02 * info["parameters"])
    return info


def distill(node, proposal, quality):
    hypothesis = node.get("economic_hypothesis") or {}
    parts = node.get("training_score", {})
    if quality is None:
        pattern, lesson = "failure", (node.get("screen_error") or node.get("validation_error")
                                      or node.get("error") or "未获得有效训练评分")
    elif parts and parts["components"]["novelty"] < .3:
        pattern, lesson = "redundant", "复筛相关性过高，尝试不同字段或经济机制"
    elif parts and parts["components"]["stability"] < .5:
        pattern, lesson = "failure", "分段方向不稳定，需要检验适用区间"
    elif parts:
        pattern, lesson = "promising", "完成完整训练，等待候选相关性裁决"
    elif quality >= .015:
        pattern, lesson = "success", "训练预测强度达到候选参考水平"
    else:
        pattern, lesson = "failure", "训练预测强度不足"
    mechanism = hypothesis.get("justification") or hypothesis.get("mechanism") or proposal.get("reason")
    return dict(pattern=pattern, lesson=lesson, mechanism=str(mechanism or proposal["name"])[:600],
                specification=str(hypothesis.get("specification", ""))[:600])


def decide(store, row, db):
    node = store.get("node", row["node"], db)
    if not node.get("memory_id"):
        return
    memory = store.get("memory", node["memory_id"], db)
    if row["state"] == "active":
        outcome, lesson = "success", "通过训练筛选，可探索互补变量与适用条件"
    elif abs(row["ic"] or 0) < .015:
        outcome, lesson = "failure", "训练绝对 IC 不足，重新检验预测机制"
    elif row.get("undefined"):
        outcome, lesson = "failure", "缺少可比较的共同样本"
    else:
        outcome, lesson = "redundant", "与已有信号重叠，未通过替换比较"
    store.put("memory", dict(memory, pattern=outcome, lesson=lesson, ic=row["ic"],
                             max_correlation=max((v for v in row["correlations"].values() if v is not None),
                                                 default=None)), db)

