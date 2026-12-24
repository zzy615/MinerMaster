"""Read-only, versioned similarity tiles."""
from collections import Counter
from functools import lru_cache
import hashlib
import json

from fastapi import HTTPException


def block(items, compare, snapshot, row, col, size, anchor=None):
    version = hashlib.sha256(json.dumps(items, sort_keys=True).encode()).hexdigest()
    if not snapshot:
        return {"snapshot": version, "items": [
            {k: v for k, v in item.items() if k not in ("path", "config")} for item in items]}
    if snapshot != version:
        raise HTTPException(409, "快照已更新")
    if not 1 <= size <= 32 or min(row, col) < 0:
        raise ValueError("矩阵范围无效")
    n = len(items)
    rows = range(row, min(row + size, n))
    cols = range(col, min(col + size, n))
    if anchor:
        rows = [next((i for i, item in enumerate(items) if item["id"] == anchor), -1)]
        if rows[0] < 0:
            raise ValueError("主因子不存在")
        cols = range(n)
    pairs = {}
    for i in rows:
        for j in cols:
            key = min(i, j), max(i, j)
            if key not in pairs:
                pairs[key] = compare(items[key[0]], items[key[1]])
    return {"matrix": [[pairs[min(i, j), max(i, j)] for j in cols] for i in rows]}


def role(param):
    name = param.split("=")[0].strip()
    if name.startswith("*"):
        return "variadic"
    if name in ("x", "y", "left", "right", "if_true", "if_false"):
        return "series"
    if name in ("window", "condition", "group"):
        return name
    return "scalar"


@lru_cache(maxsize=2048)
def tree(name, version, signatures):
    nodes = Counter()
    roots = []
    for params in signatures:
        leaves = tuple((index, role(p)) for index, p in enumerate(params))
        nodes.update(leaves)
        root = (name, leaves)
        nodes[root] += 1
        roots.append(root)
    if len(roots) > 1:
        nodes[tuple(roots)] += 1
    return nodes


def operator_block(catalog, snapshot, row, col, size):
    items, trees = [], {}
    for op in sorted(catalog, key=lambda op: op["id"]):
        params = op.get("signatures") or [op.get("params")]
        valid = [tuple(p) for p in params if isinstance(p, (tuple, list)) and p
                 and all(isinstance(x, str) and x.strip() for x in p)]
        signatures = tuple(sorted(valid))
        trees[op["id"]] = tree(op["name"], op["version"], signatures)
        items.append(dict(id=op["id"], name=op["name"], version=op["version"],
                          signatures=signatures))

    def compare(a, b):
        x, y = trees[a["id"]], trees[b["id"]]
        if x and y:
            return 2 * sum((x & y).values()) / (sum(x.values()) + sum(y.values()))
        return None

    return block(items, compare, snapshot, row, col, size)
