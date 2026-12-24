"""Bounded synthetic trial and publication of user-authored operators."""
import re

from .formula import Runtime
from .store import uid


def trial_operator(store, name, expression, params, version, dependencies, rows, kernel=None, max_window=252):
    trial = {"id": uid(), "passed": False}
    try:
        if not re.fullmatch(r"[A-Za-z0-9_.-]{1,40}", version):
            raise ValueError("版本须为 1 至 40 位字母、数字、点、下划线或连字符")
        if len(expression) > 4096 or len(params) > 16 or not 4 <= rows <= 2048:
            raise ValueError("试算超出表达式、参数或样本预算")
        runtime = Runtime(store)
        if not kernel or expression or dependencies or params != ["x", "window"]:
            raise ValueError("基础算子须声明计算核和 x、window 参数，组合式保留在研究记录")
        record = runtime.primitive(name, kernel, version, max_window=max_window)
        trial.update(passed=True, record=record, history="window − 1", rows=4)
    except (SyntaxError, ValueError, KeyError, AttributeError, TypeError, OverflowError) as error:
        trial["error"] = str(error)
    return store.put("operator_trial", trial)


def publish_trial(store, ident):
    with store.connect(immediate=True) as db:
        trial = store.get("operator_trial", ident, db)
        if not trial["passed"] or not trial.get("record", {}).get("kernel"):
            raise ValueError("试算未通过，无法发布")
        record = {**trial["record"], "status": "verified"}
        if record.get("kernel") and any(item.get("kernel") == record["kernel"] and item["name"] != record["name"]
                                        for item in store.list("operator", db)):
            raise ValueError("该基础语义已登记")
        previous = store.find("operator", record["id"], db)
        if previous and previous != record:
            raise ValueError("已存在同名版本，请使用新版本")
        return store.put("operator", record, db)
