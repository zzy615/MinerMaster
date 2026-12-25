"""Direction contracts for daily, cross-sectional MinerMaster tasks."""
import ast
from dataclasses import replace
import math

import pandas as pd

from .financial_periods import describe, metadata
from .financial_panel import financial_nodes

DIRECTIONS = {
    "quality": ("纯基本面", 25, [20, 40, 60, 120]),
    "valuation": ("基本面估值", 25, [10, 20, 40, 60]),
    "fusion": ("基本面量价融合", 30, [5, 10, 20, 40]),
    "event": ("财报事件驱动", 20, [1, 5, 10, 20]),
}
MARKET = {"close", "open", "high", "low", "volume", "openPrice", "highestPrice", "lowestPrice",
          "turnoverVol", "turnoverRate", "turnoverValue", "vwap", "preClosePrice", "amount", "vol"}
CAP = {"marketValue": 1, "total_mv": 10000}


def settings(job, primary, sources, config, protocol):
    options = job.get("fundamental")
    if not options:
        return None
    if (job.get("engine") != "minermaster" or config.mode != "cross_sectional" or not protocol
            or protocol.version not in (4, 5) or primary["asset_class"] != "equity"
            or pd.Timedelta(primary["frequency"]) != pd.Timedelta(days=1)):
        raise ValueError("基本面方向需要 MinerMaster 股票日线截面任务和第四版或第五版研究协议")
    if not isinstance(options, dict) or set(options) - DIRECTIONS.keys():
        raise ValueError("基本面研究方向无效")
    schema = {}
    for record, source in sources:
        if record["data_type"] == "financials":
            schema.update(metadata(record, source))
    primary_fields = set(job["fields"]) & {f["mapped_to"] for f in primary["fields"]}
    schema = {k: v for k, v in schema.items() if k in job["fields"]}
    caps = sorted(CAP.keys() & primary_fields)
    market = sorted(MARKET & primary_fields)
    enabled, unavailable = {}, {}
    for key, (title, weight, periods) in DIRECTIONS.items():
        if key not in options:
            continue
        params = options[key]
        if not isinstance(params, dict) or set(params) - {"weight", "horizons"}:
            raise ValueError("方向配置仅接受权重和候选周期")
        weight = params.get("weight", weight)
        if type(weight) not in (int, float) or not math.isfinite(weight) or weight <= 0:
            raise ValueError("方向权重须为有限正数")
        horizons = params.get("horizons", periods)
        horizons = replace(protocol, horizons=horizons).validate(config, job["input_start"]).horizons
        if not schema:
            unavailable[key] = "请绑定财务四表或已审核的填补面板"
        elif key == "valuation" and (not caps or not any(s["unit"] == "CNY" for s in schema.values())):
            unavailable[key] = "需要人民币财务总量及当日总市值 marketValue（元）或 total_mv（万元）"
        elif key == "fusion" and not market:
            unavailable[key] = "需要同时选取行情量价字段"
        else:
            enabled[key] = dict(title=title, weight=weight, horizons=list(horizons))
    total = sum(row["weight"] for row in enabled.values())
    for row in enabled.values():
        row["weight"] /= total
    return dict(enabled=enabled, unavailable=unavailable, schema=schema, market=market,
                caps={k: CAP[k] for k in caps}, rules="pit-v1")


def direction_protocol(protocol, settings, direction):
    if not direction:
        return protocol
    return replace(protocol, horizons=settings["enabled"][direction]["horizons"])


def instructions(plan):
    if not plan:
        return ""
    fields = ", ".join(f"{alias}={item['field']}({item['kind']},{item['unit']})"
                       for alias, item in plan["schema"].items())
    return ("\n基本面研究。为下列每个方向分别提供至少一个 branch，并在 branch 的 direction 填写英文标识。"
            + "、".join(key + "=" + row["title"] for key, row in plan["enabled"].items())
            + "。财务字段 " + fields + "。flow 是累计流量，single 是单季，stock 是存量，ratio 是比率。"
            "quality 只用财务信号。valuation 用人民币总量（流量用 fin_ttm）除以总市值，"
            "marketValue 单位元，total_mv 单位万元，系统自动折算。fusion 顶层使用 mul、add、sub 或 mask，"
            "分别提供纯财务与纯量价两侧，mask 的条件为财务分数与常数比较。event 使用 fin_age、fin_decay 或 "
            "fin_surprise。财季算子只能作用于单个财务字段或嵌套财季算子。")


def names(node):
    return {n.id for n in ast.walk(node) if isinstance(n, ast.Name)} - {
        n.func.id for n in ast.walk(node) if isinstance(n, ast.Call)}


def components(root, schema, market):
    if isinstance(root, ast.BinOp) and isinstance(root.op, (ast.Add, ast.Sub, ast.Mult)):
        left, right = root.left, root.right
        method = type(root.op).__name__
    elif isinstance(root, ast.Call) and root.func.id in {"mul", "add", "sub", "mask"}:
        left, right = root.args
        method = root.func.id
    else:
        raise ValueError("融合需用交乘、加权和差或条件筛选连接两个可独立计算的分量")
    if method == "mask":
        if not isinstance(right, ast.Call) or right.func.id not in {"gt", "ge", "lt", "le"} or names(right.args[1]):
            raise ValueError("条件融合需要财务分数与阈值比较")
        right = right.args[0]
    if names(left) <= market:
        left, right = right, left
    if not names(left) or not names(right) or not names(left) <= schema or not names(right) <= market:
        raise ValueError("融合要求两个独立的财务与量价分量")
    return {"method": method, "financial": ast.unparse(left), "market": ast.unparse(right)}


def classify(expression, plan, requested=None, categories=()):
    root = ast.parse(expression, mode="eval").body
    schema = plan["schema"]
    refs = names(root) - set(categories)
    financial = refs & schema.keys()
    market, caps = set(plan["market"]), set(plan["caps"])
    if not financial or refs - (schema.keys() | market | caps):
        raise ValueError("公式须使用已登记的财务信号和可识别的市场字段")
    for node in financial_nodes(root, schema):
        describe(node, schema)
    calls = [n for n in ast.walk(root) if isinstance(n, ast.Call)]
    parts = None
    if refs & caps:
        ratios = [(n.args[0], n.args[1]) for n in calls if n.func.id == "div"]
        ratios += [(n.left, n.right) for n in ast.walk(root) if isinstance(n, ast.BinOp) and isinstance(n.op, ast.Div)]
        if refs & market or not any(isinstance(b, ast.Name) and b.id in caps and
                (isinstance(a, ast.Name) and a.id in financial and schema[a.id]["kind"] == "stock"
                 or isinstance(a, ast.Call) and a.func.id == "fin_ttm") for a, b in ratios):
            raise ValueError("估值需要同单位财务存量或 TTM 流量除以总市值")
        key = "valuation"
    elif refs & market:
        key = "fusion"
        parts = components(root, set(schema), market)
    elif any(n.func.id in {"fin_age", "fin_decay", "fin_surprise"} for n in calls):
        key = "event"
    else:
        key = "quality"
    if key not in plan["enabled"] or requested is not None and requested != key:
        raise ValueError(f"公式实际方向为{DIRECTIONS[key][0]}，与任务选择或提议方向不符")
    return {"direction": key, "title": DIRECTIONS[key][0], "components": parts}


def priority_order(plan):
    return sorted(plan["enabled"], key=lambda key: -plan["enabled"][key]["weight"])
