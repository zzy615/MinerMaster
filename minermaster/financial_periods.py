"""Financial expressions run on disclosure events before projection to trading bars."""
import ast
from dataclasses import dataclass
from datetime import date
from itertools import groupby
from math import isfinite, nan
from statistics import pstdev, fmean

import numpy as np

OPERATORS = {
    "fin_lag": (["x", "n"], "前 n 个财季的值", "n 季"),
    "fin_delta": (["x", "n"], "本期减前 n 季，保留原单位", "n 季"),
    "fin_yoy": (["x"], "同比差额除以基期绝对值，流量转单季", "4 季"),
    "fin_qoq": (["x"], "环比差额除以基期绝对值，流量转单季", "1 季"),
    "fin_single": (["x"], "累计流量还原单季，优先单季原值", "同年上季"),
    "fin_ttm": (["x"], "连续四个单季流量之和", "4 个单季"),
    "fin_stability": (["x", "n"], "含本期 n 季总体标准差的相反数", "n 季"),
    "fin_surprise": (["x"], "同比差额相对先前八个同比差额的标准分", "13 季"),
    "fin_age": (["x"], "首次可用日起经过的市场交易日数", "事件起点"),
    "fin_decay": (["x", "h"], "按交易日半衰期 h 衰减", "事件起点"),
}
BOUNDARY = {"fin_age", "fin_decay"}
FLOWS = {"revenue", "total_revenue", "n_income", "n_income_attr_p", "net_profit",
         "n_cashflow_act", "n_cashflow_inv_act", "n_cash_flows_fnc_act", "operate_profit",
         "total_profit", "oper_cost", "total_cogs", "sell_exp", "admin_exp", "rd_exp",
         "ebit", "ebitda", "income_tax", "c_fr_sale_sg", "c_paid_goods_s"}
RATIOS = {"roe", "roa", "roic", "grossprofit_margin", "netprofit_margin", "debt_to_assets",
          "current_ratio", "quick_ratio", "assets_turn", "roe_waa", "roe_dt", "cash_ratio",
          "ar_turn", "ca_turn", "fa_turn", "assets_to_eqt", "q_roe", "q_roa"}


def metadata(record, source):
    profile = record.get("financial_profile") or ""
    imputed = record.get("financial_imputation")
    evidence = "imputed" if imputed else source.get("financial_mode", "verified_original")
    result = {}
    for field, alias in source["fields"].items():
        base = field.removesuffix("__quarter")
        if profile.startswith(("01_", "03_")) and base in FLOWS:
            kind = "single" if field != base else "flow"
            unit = "CNY"
        elif profile.startswith("02_") and base not in {"total_share", "ts_code", "period_end"}:
            kind, unit = "stock", "CNY"
        elif (profile.startswith("04_") or imputed) and base in RATIOS:
            kind = "ratio"
            unit = "percent" if base.startswith(("roe", "roa", "roic", "q_roe", "q_roa")) or base.endswith(("margin", "_assets")) else "ratio"
        else:
            raise ValueError(f"{field} 未登记财务口径或单位，请选择已支持的指标")
        result[alias] = dict(field=base, kind=kind, unit=unit, source=record["id"], version=record["version"],
                             evidence=evidence, period="period_end", time="available_at",
                             max_age_seconds=source.get("max_age_seconds"))
    return result


def validate_call(node):
    name = node.func.id
    if len(node.args) != len(OPERATORS[name][0]):
        raise ValueError(f"{name} 参数数量错误")
    if len(node.args) == 2:
        arg = node.args[1]
        value = arg.value if isinstance(arg, ast.Constant) else None
        if name == "fin_decay":
            if type(value) not in (int, float) or not isfinite(value) or value <= 0:
                raise ValueError("半衰期须为有限正数")
        elif type(value) is not int or not (2 if name == "fin_stability" else 1) <= value <= 400:
            raise ValueError("财季窗口须为正整数，稳定性至少两季，历史预算最多 400 季")


def describe(node, schema):
    if isinstance(node, ast.Name) and node.id in schema:
        kind = schema[node.id]["kind"]
        return node.id, kind, int(kind == "single")
    if not isinstance(node, ast.Call) or node.func.id not in OPERATORS:
        raise ValueError("财报窗口仅接受财报字段及财季算子，不能混入日线")
    validate_call(node)
    name = node.func.id
    alias, kind, history = describe(node.args[0], schema)
    if kind == "daily":
        raise ValueError("交易日龄和衰减结果不可作为财季输入")
    if name in BOUNDARY:
        return alias, "daily", history
    if name in {"fin_single", "fin_ttm"} and kind not in {"flow", "single"}:
        raise ValueError("单季与 TTM 仅接受流量")
    n = node.args[1].value if len(node.args) == 2 else 0
    lookback = {"fin_lag": n, "fin_delta": n, "fin_stability": n - 1, "fin_single": 0,
                "fin_ttm": 3, "fin_qoq": 1, "fin_yoy": 4, "fin_surprise": 12}[name]
    split = kind == "flow" and name in {"fin_single", "fin_ttm", "fin_qoq", "fin_yoy", "fin_surprise"}
    history += lookback + int(split)
    if history > 400:
        raise ValueError("嵌套财报历史超过 400 季预算")
    return alias, "single" if name == "fin_single" else "derived", history


@dataclass(frozen=True, slots=True)
class Event:
    stamp: int
    quarter: int
    basis: str
    value: float
    origin: str = "original"


def quarter_number(period):
    day = date.fromisoformat(str(period)[:10])
    if (day.month, day.day) not in {(3, 31), (6, 30), (9, 30), (12, 31)}:
        return None
    return day.year * 4 + day.month // 3 - 1


def calculate(node, q, history, kind, used, single=False):
    if isinstance(node, ast.Name):
        def read(period, basis):
            event = history.get((period, basis))
            if event is None:
                return nan
            used.add(event)
            return event.value
        if kind == "single" or single and kind == "flow":
            if (q, "single_quarter") in history:
                return read(q, "single_quarter")
            current = read(q, "consolidated")
            return current if q % 4 == 0 else current - read(q - 1, "consolidated")
        return read(q, "consolidated")
    name = node.func.id
    arg = node.args[0]
    n = node.args[1].value if len(node.args) == 2 else 0

    def at(period):
        return calculate(arg, period, history, kind, used,
                         name in {"fin_single", "fin_ttm", "fin_qoq", "fin_yoy", "fin_surprise"})

    if name == "fin_lag":
        return at(q - n)
    if name == "fin_delta":
        return at(q) - at(q - n)
    if name in {"fin_yoy", "fin_qoq"}:
        base = at(q - (4 if name == "fin_yoy" else 1))
        return (at(q) - base) / abs(base) if base else nan
    if name == "fin_ttm":
        return sum(at(q - i) for i in range(4))
    if name == "fin_stability":
        values = [at(q - i) for i in range(n)]
        return -pstdev(values) if all(map(isfinite, values)) else nan
    if name == "fin_surprise":
        past = [at(q - i) - at(q - i - 4) for i in range(1, 9)]
        if not all(map(isfinite, past)) or not (sigma := pstdev(past)):
            return nan
        return (at(q) - at(q - 4) - fmean(past)) / sigma
    return at(q)


def snapshots(node, events, kind):
    history = {}
    latest = -1
    previous = None
    for stamp, batch in groupby(events, key=lambda e: e.stamp):
        for event in batch:
            history.setdefault((event.quarter, event.basis), event)
            latest = max(latest, event.quarter)
        used = set()
        value = calculate(node, latest, history, kind, used)
        signature = latest, frozenset(used)
        if signature != previous:
            yield stamp, latest, value, sorted(used, key=lambda e: (e.quarter, e.basis))
            previous = signature


def project(node, events, kind, calendar, stamps):
    rows = list(snapshots(node, events, kind))
    values = np.full(len(stamps), np.nan)
    quarters = np.full(len(stamps), -1, dtype=np.int32)
    if not rows:
        return values, quarters, rows
    times, periods, numbers, _ = zip(*rows)
    positions = np.searchsorted(times, stamps, side="right") - 1
    valid = positions >= 0
    indices = positions[valid]
    values[valid] = np.asarray(numbers)[indices]
    quarters[valid] = np.asarray(periods)[indices]
    if isinstance(node, ast.Call) and node.func.id in BOUNDARY:
        age = np.searchsorted(calendar, stamps[valid]) - np.searchsorted(calendar, times)[indices]
        if node.func.id == "fin_age":
            values[valid] = np.where(np.isfinite(values[valid]), age, nan)
        else:
            values[valid] *= np.exp2(-age / node.args[1].value)
    return values, quarters, rows
