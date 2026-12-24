import ast

from .formula import BUILTINS, INFIX, builtin_catalog
from .alpha_operators import STATEFUL

FIELD_LABELS = {
    "open": "开盘价", "openPrice": "开盘价", "close": "收盘价", "closePrice": "收盘价",
    "high": "最高价", "highestPrice": "最高价", "low": "最低价", "lowestPrice": "最低价",
    "volume": "成交量", "turnoverRate": "换手率",
}
SYMBOLS = {"add": "+", "sub": "−", "mul": "×", "gt": ">", "ge": "≥", "lt": "<",
           "le": "≤", "eq": "=", "ne": "≠"}
NOTATION = {
    "cs_group_demean": "行业内去均值", "cs_group_rank": "行业内百分位",
    "cs_rank": "Rank截面", "cs_zscore": "Z截面", "cs_demean": "去均值截面",
    "ts_mean": "均值", "ts_std": "标准差", "ts_rank": "Rank时间", "ts_corr": "Corr时间",
    "ts_min": "最小值", "ts_max": "最大值", "ts_sum": "求和", "ts_quantile": "分位数",
    "ts_ema": "EMA", "ts_reg_slope": "斜率", "ts_decay_linear": "线性加权均值",
    "fin_single": "单季", "fin_ttm": "滚动四季", "fin_yoy": "财季同比", "fin_qoq": "财季环比",
    "fin_surprise": "盈利意外", "fin_stability": "财季稳定性", "fin_age": "披露日龄", "fin_decay": "披露衰减",
    "where": "若", "clip": "裁剪",
}
SEMANTICS = {
    "div": "D(a, b)：正常分母取 a/b。面板零分母返回 0，标量零分母返回 a×0，缺失分母保留缺失。",
    "cs_rank": "同一 bar 在有效标的之间计算百分位排名，并列取平均名次，缺失值保留。",
    "ts_rank": "当前值在完整时间窗口中的百分位排名，并列取平均名次。",
    "ts_std": "完整时间窗口的样本标准差，自由度为 1。",
    "cs_zscore": "截面去均值后除以样本标准差，标准差为零时结果缺失。",
    "where": "第一个参数为真时取第二个值，否则取第三个值。",
}


def describe_formula(runtime, expression, fields, versions, *, categorical=()):
    glossary = {row["name"]: row["description"] for row in builtin_catalog()}
    operators = {}
    try:
        definition = runtime.parse(expression, fields, versions, categorical=categorical)
        def remember(name):
            if name in operators:
                return
            version = definition.versions.get(name, "1")
            description = SEMANTICS.get(name, glossary.get(name))
            if name not in BUILTINS:
                record = runtime.custom(name, version)
                description = record.get("description") or record.get("expression")
                if record.get("kernel"):
                    description += "。完整窗口前及输入缺失时结果缺失。"
                elif record.get("dependencies"):
                    description += "。依赖 " + ", ".join(f"{k}@{v}" for k, v in record["dependencies"].items())
            elif name.startswith("ts_") and name not in {"ts_lag", "ts_delta", *STATEFUL}:
                description += " 需要完整窗口，窗口不足时结果缺失。"
            operators[name] = {"name": name, "version": version, "description": description}

        def invoke(name, args):
            remember(name)
            if name in SYMBOLS:
                return f"({args[0]} {SYMBOLS[name]} {args[1]})"
            if name == "div":
                return f"D({args[0]}, {args[1]})"
            if name == "neg":
                return f"−({args[0]})"
            if name == "abs":
                return f"|{args[0]}|"
            if name == "log":
                return f"ln(|{args[0]}|)"
            if name == "sqrt":
                return f"√(|{args[0]}|)"
            if name in {"fin_lag", "fin_delta"}:
                prior = f"({args[0]})[Q − {args[1]} 财季]"
                return prior if name == "fin_lag" else f"({args[0]} − {prior})"
            if name == "fin_decay":
                args[-1] += " 交易日"
            if name in {"ts_lag", "ts_delta"}:
                prior = f"({args[0]})[t − {args[1]} bar]"
                return prior if name == "ts_lag" else f"({args[0]} − {prior})"
            display = NOTATION.get(name, name)
            if name.startswith("ts_") and name in BUILTINS and name not in STATEFUL or name not in BUILTINS and runtime.custom(
                    name, definition.versions[name]).get("kernel"):
                args[-1] += " bar"
            if name not in BUILTINS:
                display += f"@{definition.versions[name]}"
            return f"{display}({', '.join(args)})"

        def render(node):
            if isinstance(node, ast.Name):
                return node.id
            if isinstance(node, ast.Constant):
                return str(node.value)
            if isinstance(node, ast.UnaryOp):
                return invoke("neg", [render(node.operand)]) if isinstance(node.op, ast.USub) else render(node.operand)
            if isinstance(node, ast.BinOp):
                return invoke(INFIX[type(node.op)], [render(node.left), render(node.right)])
            return invoke(node.func.id, [render(arg) for arg in node.args])

        return {"status": "available", "math": "F = " + render(ast.parse(expression, mode="eval").body),
                "fields": [{"name": name, "label": FIELD_LABELS.get(name, name)} for name in definition.fields],
                "operators": list(operators.values()), "history_bars": runtime.history(expression, definition.versions)}
    except (AttributeError, KeyError, SyntaxError, TypeError, ValueError, OverflowError, RecursionError) as error:
        return {"status": "unavailable", "reason": str(error)}


def factor_explanation(factor, formula):
    hypothesis = factor.get("economic_hypothesis")
    config = (factor.get("report") or {}).get("config") or {}
    labels = [item["label"] for item in formula.get("fields", [])]
    return {"source": "model_hypothesis" if hypothesis else "mechanical",
            "hypothesis": hypothesis,
            "mechanics": "计算字段为 " + "、".join(labels) + "。各运算的计算含义见公式定义。" if labels else None,
            "proposed_expression": factor.get("proposed_expression"),
            "source_node_id": factor.get("source_node_id"),
            "final_direction": config.get("direction")}

