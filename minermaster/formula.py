"""A small, typed expression language. User text is parsed, never eval'ed."""
import ast
import hashlib
import json
import operator
import re
from dataclasses import dataclass

import numpy as np
import pandas as pd

from .alpha_operators import (BOOLEAN_ARGS, BOOLEAN_OUTPUT, GROUP_OPERATORS, OPERATORS,
                              PAIR_WINDOW, STATEFUL, compute_alpha, elementwise)
from .primitives import (check_window, compute_primitive, minimum_window, primitive_description, primitive_name,
                         primitive_signature, validate_primitive)

from .financial_periods import OPERATORS as FINANCIAL, validate_call

BUILTINS = {
    **{name: len(params) for name, (params, _, _) in FINANCIAL.items()},
    "abs": 1, "log": 1, "sqrt": 1, "neg": 1,
    "add": 2, "sub": 2, "mul": 2, "div": 2,
    "cs_rank": 1, "cs_zscore": 1,
    "ts_mean": 2, "ts_std": 2, "ts_rank": 2, "ts_delta": 2, "ts_lag": 2, "ts_corr": 3,
    "ts_min": 2, "ts_max": 2, "ts_sum": 2, "ts_decay_linear": 2, "cs_demean": 1,
    "clip": 3, "where": 3, "gt": 2, "ge": 2, "lt": 2, "le": 2, "eq": 2, "ne": 2,
    "ts_quantile": 3, "ts_ema": 3, "ts_reg_slope": 2,
    **{name: len(parameters) for name, (parameters, _) in OPERATORS.items()},
}
COMPARISONS = {"gt": operator.gt, "ge": operator.ge, "lt": operator.lt,
               "le": operator.le, "eq": operator.eq, "ne": operator.ne}
ROLLING = {"ts_mean": "mean", "ts_min": "min", "ts_max": "max", "ts_sum": "sum"}
LEGACY_RANDOM_OPERATORS = ("add", "sub", "mul", "div", "neg", "abs", "ts_mean", "ts_delta", "cs_rank")
RANDOM_OPERATORS = (*LEGACY_RANDOM_OPERATORS, "ts_min", "ts_max", "ts_sum", "ts_decay_linear", "cs_demean")
ENGINE_OPERATORS = {
    "random": RANDOM_OPERATORS,
    "gplearn": ("add", "sub", "mul", "div", "neg", "abs"),
    "alphaforge": ("add", "sub", "mul", "div", "neg", "abs", "ts_mean", "ts_delta"),
    "minermaster": tuple(BUILTINS),
}


def builtin_catalog():
    descriptions = {
        **{name: description for name, (_, description) in OPERATORS.items()},
        "abs": "绝对值", "neg": "取反", "log": "绝对值的自然对数", "sqrt": "绝对值的平方根",
        "add": "加法", "sub": "减法", "mul": "乘法", "div": "除法，零分母返回零",
        "cs_rank": "同一时点截面的百分位排名", "cs_zscore": "同一时点截面标准化",
        "cs_demean": "减去同一时点的截面均值",
        "ts_lag": "历史位移", "ts_delta": "与历史值之差", "ts_mean": "滚动均值",
        "ts_std": "滚动标准差", "ts_rank": "滚动百分位排名", "ts_corr": "滚动 Pearson 相关性",
        "ts_min": "滚动最小值", "ts_max": "滚动最大值", "ts_sum": "滚动和",
        "ts_decay_linear": "线性加权均值，权重从最早的 1 递增到最新的 window",
        "clip": "裁剪到给定数值范围", "where": "按布尔条件逐元素选择数值",
        "gt": "大于", "ge": "大于等于", "lt": "小于", "le": "小于等于",
        "eq": "等于", "ne": "不等于",
        "ts_quantile": "完整历史窗口的线性插值分位数",
        "ts_ema": "定长窗口指数均值，以窗口第一个观测初始化",
        "ts_reg_slope": "对窗口内 bar 序号的最小二乘斜率",
    }
    signatures = {"where": ["condition", "if_true", "if_false"], "clip": ["x", "lower", "upper"],
                  "ts_corr": ["x", "y", "window"], "ts_quantile": ["x", "quantile", "window"],
                  "ts_ema": ["x", "span", "window"]}
    signatures.update({name: list(parameters) for name, (parameters, _) in OPERATORS.items()})
    catalog = []
    for name, arity in BUILTINS.items():
        category = "time_series" if name.startswith("ts_") else "cross_sectional" if name.startswith("cs_") else "numeric"
        params = signatures.get(name, ["x", "window"] if category == "time_series" else ["x", "y"][:arity])
        if name in COMPARISONS or name in BOOLEAN_OUTPUT or name in {"where", "mask"}:
            category = "conditional"
        history = "window" if name in {"ts_lag", "ts_delta"} else "window − 1" if category == "time_series" else "0"
        if name in STATEFUL:
            history = "从任务读取起点累积"
        if name in FINANCIAL:
            params, description, history = FINANCIAL[name]
            category = "financial"
            descriptions[name] = description + "。须有实际披露时点，缺期保留缺失。"
        catalog.append(dict(id=f"{name}@1", name=name, version="1", arity=arity, params=params,
                            category=category, description=descriptions[name], status="verified",
                            history=history, output="boolean" if name in COMPARISONS or name in BOOLEAN_OUTPUT else "numeric",
                            **({"requires": "financial", "example": f"{name}(revenue" + (", 4)" if arity == 2 else ")"),
                                "domain": "n 为 1–400 整数，稳定性至少 2，h 为正交易日数"} if name in FINANCIAL else {}),
                            **({"requires": "industry", "parameter_types": {"group": "category"}} if name in GROUP_OPERATORS else {}),
                            engines=[engine for engine, ops in ENGINE_OPERATORS.items() if name in ops]))
    return catalog


INFIX = {ast.Add: "add", ast.Sub: "sub", ast.Mult: "mul", ast.Div: "div", ast.USub: "neg"}


def candidate_complexity(expression):
    operations = []
    for node in ast.walk(ast.parse(expression, mode="eval")):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            operations.append(node.func.id)
        elif isinstance(node, (ast.BinOp, ast.UnaryOp)) and type(node.op) in INFIX:
            if not (isinstance(node, ast.UnaryOp) and isinstance(node.operand, ast.Constant)):
                operations.append(INFIX[type(node.op)])
    meaningful = set(operations) - {"neg", "abs"}
    if not 2 <= len(operations) <= 8 or len(meaningful) < 2:
        raise ValueError("MinerMaster 公式须含 2–8 次运算和至少两种有效运算；取反和绝对值不计入种类")


def operator_references(expression, versions):
    uses = {f"{name}@{version}" for name, version in versions.items()}
    for node in ast.walk(ast.parse(expression, mode="eval")):
        if isinstance(node, (ast.BinOp, ast.UnaryOp)) and type(node.op) in INFIX:
            uses.add(f"{INFIX[type(node.op)]}@1")
    return uses


def operator_catalog(store, custom):
    rows = builtin_catalog()
    custom_by_id = {item["id"]: item for item in custom}
    runtime = Runtime(store)
    for item in custom:
        verified = item["status"] == "verified"
        try:
            history = ("window − 1" if item.get("kernel") else
                       runtime.history(item["expression"], item["dependencies"])) if verified else None
        except (KeyError, ValueError):
            history = None
        legacy_round = re.fullmatch(r"([0-9a-f]{32}):round:(\d+)", str(item["version"]))
        publication = item.get("publication") or (
            {"source": "minermaster", "task_id": legacy_round[1], "round": int(legacy_round[2])}
            if legacy_round else {"source": "manual"}
        )
        display = {}
        kernel = item.get("kernel")
        if kernel and verified:
            rule = item.get("rule") or {}
            display["description"] = primitive_description(kernel, rule)
            if re.fullmatch(re.escape(kernel) + r"_[0-9a-f]{12}", item["name"]):
                display["display_name"] = primitive_name(kernel, rule)
        rows.append({**item, **display, "category": "custom", "history": history, "output": "numeric", "publication": publication,
                     "engines": ["minermaster"] if verified and history is not None else []})
    references = {item["id"]: [] for item in rows}

    with store.connect() as db:
        active = list(db.execute("""
            SELECT id, json_extract(body,'$.expression'), json_extract(body,'$.operator_versions')
            FROM records WHERE kind='factor' AND json_extract(body,'$.status')='active'
            ORDER BY rowid DESC
        """))
    for ident, expression, versions in active:
        remaining = operator_references(expression, json.loads(versions) if versions else {})
        seen = set()
        while remaining:
            key = remaining.pop()
            if key in seen:
                continue
            seen.add(key)
            if key in references:
                references[key].append({"id": ident, "expression": expression})
            if key in custom_by_id:
                item = custom_by_id[key]
                if not item.get("kernel"):
                    remaining.update(operator_references(item["expression"], item["dependencies"]) - seen)
    return [{**item, "factors": references[item["id"]]} for item in rows]


@dataclass
class Definition:
    expression: str
    fields: list
    versions: dict
    id: str
    depth: int


class Runtime:
    def __init__(self, store=None):
        self.store = store
        self.operators = {}

    def primitive(self, name, kernel, version, *, max_window=252, rule=None):
        if not isinstance(name, str) or not name.isidentifier() or name in BUILTINS:
            raise ValueError("基础算子名称无效或已内置")
        rule = validate_primitive(kernel, max_window, rule)
        description = primitive_description(kernel, rule)
        record = {"id": f"{name}@{version}", "name": name, "version": version, "kernel": kernel,
                  "max_window": max_window, "expression": "", "description": description,
                  "params": ["x", "window"], "dependencies": {}, "status": "verified",
                  **({"rule": rule} if rule else {})}
        legacy = self.store.list("operator") if self.store else []
        if any(primitive_signature(row) == primitive_signature(record) and row["name"] != name for row in legacy):
            raise ValueError("该基础语义已存在，属于别名")
        return record

    def register(self, name, expression, params=("x",), version="1", publish=False, persist=True, versions=None):
        if not isinstance(name, str) or not name.isidentifier() or name in BUILTINS or not isinstance(params, (tuple, list)) or not params:
            raise ValueError("算子名称或参数无效")
        if any(not isinstance(p, str) or not p.isidentifier() for p in params) or len(set(params)) != len(params):
            raise ValueError("算子参数须为不重复的字段名")
        definition = self.parse(expression, set(params), versions)
        record = {"id": f"{name}@{version}", "name": name, "expression": expression, "params": list(params),
                  "version": version, "dependencies": definition.versions, "status": "candidate"}
        if publish:
            probe = pd.DataFrame({"A": np.arange(1., 21.), "B": np.arange(2., 22.)})
            result = self.compute(expression, {p: probe for p in params}, versions=definition.versions)
            if not isinstance(result, pd.DataFrame) or result.shape != probe.shape or np.isinf(result.to_numpy()).any():
                raise ValueError("算子输入输出验证失败")
            record["status"] = "verified"
        if self.store and persist:
            try:
                old = self.store.get("operator", record["id"])
                if old != record:
                    raise ValueError("已有算子版本不可覆盖，请使用新版本")
            except KeyError:
                pass
            self.store.put("operator", record)
        if publish:
            self.operators[record["id"]] = record
        return record

    def custom(self, name, version):
        key = f"{name}@{version}"
        if key not in self.operators and self.store:
            self.operators[key] = self.store.get("operator", key)
        record = self.operators.get(key)
        if not record or record["status"] != "verified":
            raise ValueError(f"算子未验证: {key}")
        return record

    def history(self, expression, versions=None):
        """How many prior panel rows a validated expression can depend on."""
        def visit(node, operator_versions, active):
            if isinstance(node, ast.Call):
                name = node.func.id
                lag = max((visit(arg, operator_versions, active) for arg in node.args), default=0)
                if name in BUILTINS:
                    if name in ("ts_lag", "ts_delta"):
                        return lag + node.args[-1].value
                    if name.startswith("ts_") and name not in STATEFUL:
                        return lag + node.args[-1].value - 1
                    return lag
                version = operator_versions.get(name, "1")
                key = (name, version)
                if key in active:
                    raise ValueError("算子历史依赖存在循环")
                custom = self.custom(name, version)
                if custom.get("kernel"):
                    return lag + node.args[-1].value - 1
                return lag + visit(ast.parse(custom["expression"], mode="eval").body,
                                   custom.get("dependencies", {}), active | {key})
            return max((visit(child, operator_versions, active) for child in ast.iter_child_nodes(node)), default=0)

        return visit(ast.parse(expression, mode="eval").body, versions or {}, set())

    def stateful(self, expression, versions):
        for node in ast.walk(ast.parse(expression, mode="eval")):
            if not isinstance(node, ast.Call):
                continue
            name = node.func.id
            if name in STATEFUL:
                return True
            if name not in BUILTINS:
                custom = self.custom(name, versions.get(name, "1"))
                if not custom.get("kernel") and self.stateful(custom["expression"], custom["dependencies"]):
                    return True
        return False

    def expanded_depth(self, tree, versions):
        count = 0
        maximum = 0

        def visit(node, bindings, depth, active):
            nonlocal count, maximum
            count += 1
            maximum = max(depth, maximum)
            if count > 512 or depth > 32:
                raise ValueError("组合算子展开后超过节点或深度上限")
            if isinstance(node, ast.Call) and node.func.id not in BUILTINS:
                name = node.func.id
                key = (name, bindings.get(name, "1"))
                if key in active:
                    raise ValueError("组合算子依赖存在循环")
                record = self.custom(*key)
                if not record.get("kernel"):
                    visit(ast.parse(record["expression"], mode="eval").body, record["dependencies"], depth + 1, active | {key})
            for child in ast.iter_child_nodes(node):
                visit(child, bindings, depth + 1, active)

        visit(tree, versions, 0, set())
        return maximum

    def parse(self, expression, fields, versions=None, *, categorical=()):
        tree = ast.parse(expression, mode="eval")
        if len(list(ast.walk(tree))) > 128:
            raise ValueError("公式复杂度超限")
        used, deps = set(), {}
        versions = versions or {}

        categorical = set(categorical)

        def check(node, depth=0, condition=False, group=False):
            if depth > 16:
                raise ValueError("公式深度超限")
            comparison = (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                          and (node.func.id in COMPARISONS or node.func.id in BOOLEAN_OUTPUT))
            if comparison != condition:
                raise ValueError("布尔比较只可用于条件参数")
            if group and not isinstance(node, ast.Name):
                raise ValueError("行业分组需要分类字段")
            if isinstance(node, ast.Name):
                if node.id not in fields:
                    raise ValueError(f"缺少字段: {node.id}")
                if (node.id in categorical) != group:
                    raise ValueError("行业分类只允许作为分组参数，分组参数须为行业分类")
                used.add(node.id)
            elif isinstance(node, ast.Constant):
                if type(node.value) not in (int, float) or not np.isfinite(node.value):
                    raise ValueError("仅允许有限数字常量")
            elif isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
                check(node.operand, depth + 1)
            elif isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Sub, ast.Mult, ast.Div)):
                check(node.left, depth + 1)
                check(node.right, depth + 1)
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and not node.keywords:
                name = node.func.id
                version = versions.get(name, "1")
                count = BUILTINS.get(name)
                primitive = None
                if count is not None and version != "1":
                    raise ValueError("内置算子版本不存在")
                if count is None:
                    custom = self.custom(name, version)
                    count = len(custom["params"])
                    primitive = custom if custom.get("kernel") else None
                if len(node.args) != count:
                    raise ValueError(f"算子 {name} 参数数量错误")
                if name in FINANCIAL:
                    validate_call(node)
                if name == "clip":
                    try:
                        lower, upper = [ast.literal_eval(value) for value in node.args[1:]]
                        if any(type(value) not in (int, float) or not np.isfinite(value) for value in (lower, upper)) or lower > upper:
                            raise ValueError()
                    except (ValueError, TypeError, OverflowError):
                        raise ValueError("clip 的边界须为有序的有限数值常量") from None
                if primitive:
                    window = node.args[1]
                    check_window(window.value if isinstance(window, ast.Constant) else None, primitive["max_window"],
                                 minimum_window(primitive.get("rule")))
                elif name.startswith("ts_") and name not in STATEFUL:
                    window = node.args[-1]
                    if not isinstance(window, ast.Constant) or type(window.value) is not int or not 1 <= window.value <= 100000:
                        raise ValueError("时间窗口须为正整数，禁止未来位移")
                if name in {"ts_quantile", "ts_ema"}:
                    argument = node.args[1]
                    if not isinstance(argument, ast.Constant) or type(argument.value) not in (int, float):
                        raise ValueError("分位数和 span 参数须为数值常量")
                    value = argument.value
                    if (name == "ts_quantile" and not 0 <= value <= 1) or (name == "ts_ema" and not 1 <= value <= window.value):
                        raise ValueError("分位数范围是 [0,1]，EMA span 范围是 [1,window]")
                if (name == "ts_reg_slope" or name in PAIR_WINDOW) and window.value < 2:
                    raise ValueError("回归或协方差至少需要 2 根 bar")
                if name in {"cs_scale", "ts_wma", "ts_sma_window", *STATEFUL}:
                    try:
                        parameters = [ast.literal_eval(value) for value in
                                      (node.args[1:] if name in {"cs_scale", *STATEFUL} else node.args[1:-1])]
                        if any(type(v) not in (int, float) or not np.isfinite(v) for v in parameters):
                            raise ValueError()
                        if name == "cs_scale" and parameters[0] < 0 or name == "ts_wma" and not 0 < parameters[0] <= 1:
                            raise ValueError()
                        if name in {"ts_sma_window", *STATEFUL} and not 0 < parameters[0] <= parameters[1]:
                            raise ValueError()
                    except (TypeError, ValueError, OverflowError):
                        raise ValueError(f"{name} 参数超出数值域") from None
                deps[name] = version
                for index, arg in enumerate(node.args):
                    check(arg, depth + 1, condition=(name == "where" and index == 0
                          or index in BOOLEAN_ARGS.get(name, ())), group=name in GROUP_OPERATORS and index == 1)
            else:
                raise ValueError("不允许的公式语法")
        check(tree.body)
        depth = self.expanded_depth(tree.body, deps)
        canonical = ast.dump(tree, annotate_fields=True, include_attributes=False)
        ident = hashlib.sha256(json.dumps([canonical, deps], sort_keys=True).encode()).hexdigest()
        return Definition(ast.unparse(tree), sorted(used), deps, ident, depth)

    def compute(self, expression, fields, versions=None, *, financial=None):
        definition = self.parse(expression, fields, versions, categorical={
            name for name, value in fields.items() if getattr(value, "attrs", {}).get("classification")})
        tree = ast.parse(expression, mode="eval")
        if financial is not None:
            fields = financial.prepare(tree.body, fields)

        def divide(a, b):
            if financial is not None:
                if isinstance(b, pd.DataFrame):
                    return a / b.replace(0, np.nan)
                return a / b if b else a * np.nan
            if isinstance(b, pd.DataFrame):
                result = a / b.replace(0, np.nan)
                return result.where(b.ne(0), 0)
            return a / b if b != 0 else a * 0
        binary = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: divide}

        def execute(node, environment, nullable=False):
            if isinstance(node, ast.Name):
                return environment[node.id]
            if isinstance(node, ast.Constant):
                return node.value
            if isinstance(node, ast.UnaryOp):
                return (-1 if isinstance(node.op, ast.USub) else 1) * execute(node.operand, environment)
            if isinstance(node, ast.BinOp):
                return binary[type(node.op)](execute(node.left, environment), execute(node.right, environment))
            name = node.func.id
            if name in FINANCIAL:
                if financial is None:
                    raise ValueError("财报算子需要已绑定的财报事件输入")
                return financial.resolve(node)
            args = [execute(a, environment, index in BOOLEAN_ARGS.get(name, ()))
                    for index, a in enumerate(node.args)]
            if name in ("add", "sub", "mul", "div"):
                return binary[{"add": ast.Add, "sub": ast.Sub, "mul": ast.Mult, "div": ast.Div}[name]](*args)
            x = args[0]
            if name == "abs": return abs(x)
            if name == "neg": return -x
            if name == "log": return np.log(abs(x).replace(0, np.nan)) if isinstance(x, pd.DataFrame) else np.log(abs(x)) if x != 0 else np.nan
            if name == "sqrt": return np.sqrt(abs(x))
            if name == "cs_rank": return x.rank(axis=1, pct=True, method="average")
            if name == "cs_zscore": return x.sub(x.mean(axis=1), axis=0).div(x.std(axis=1).replace(0, np.nan), axis=0)
            if name == "cs_demean": return x.sub(x.mean(axis=1), axis=0)
            if name == "clip": return x.clip(*args[1:]) if isinstance(x, pd.DataFrame) else np.clip(x, *args[1:])
            if name in COMPARISONS:
                return elementwise(*args, COMPARISONS[name]) if nullable else COMPARISONS[name](*args)
            if name in OPERATORS:
                return compute_alpha(name, args)
            if name == "where":
                template = next((item for item in args if isinstance(item, pd.DataFrame)), None)
                if template is not None and any(isinstance(item, pd.DataFrame) and
                                                (not item.index.equals(template.index) or not item.columns.equals(template.columns))
                                                for item in args):
                    raise ValueError("条件分支需使用相同的标的和时间索引")
                result = np.where(*args)
                if isinstance(node.args[0], ast.Call) and node.args[0].func.id in BOOLEAN_OUTPUT:
                    result = np.where(pd.isna(args[0]), np.nan, result)
                return result.item() if template is None else pd.DataFrame(result, index=template.index, columns=template.columns)
            if name in ROLLING:
                return getattr(x.rolling(args[1], min_periods=args[1]), ROLLING[name])()
            if name == "ts_decay_linear":
                window = args[1]
                positions = np.arange(1, len(x) + 1, dtype=float)
                rolling_sum = x.rolling(window, min_periods=window).sum()
                weighted_sum = x.mul(positions, axis=0).rolling(window, min_periods=window).sum()
                return (weighted_sum - rolling_sum.mul(positions - window, axis=0)) / (window * (window + 1) / 2)
            if name == "ts_lag": return x.shift(args[1])
            if name == "ts_delta": return x.diff(args[1])
            if name == "ts_std": return x.rolling(args[1], min_periods=args[1]).std()
            if name == "ts_rank": return x.rolling(args[1], min_periods=args[1]).rank(pct=True)
            if name == "ts_corr": return x.rolling(args[2], min_periods=args[2]).corr(args[1])
            if name == "ts_quantile": return x.rolling(args[2], min_periods=args[2]).quantile(args[1])
            if name == "ts_ema":
                span, window = args[1:]
                alpha = 2. / (span + 1)
                weights = alpha * (1 - alpha)**np.arange(window - 1, -1, -1)
                weights[0] = (1 - alpha)**(window - 1)
                return x.rolling(window, min_periods=window).apply(lambda block: block @ weights, raw=True)
            if name == "ts_reg_slope":
                window = args[1]
                bar = np.arange(len(x), dtype=float)
                centered = bar - (window - 1) / 2
                weighted = x.mul(bar, axis=0).rolling(window, min_periods=window).sum()
                return (weighted - x.rolling(window, min_periods=window).sum().mul(centered, axis=0)) / (window * (window**2 - 1) / 12)
            record = self.custom(name, definition.versions[name])
            if record.get("kernel"):
                return compute_primitive(record["kernel"], *args, record["max_window"], record.get("rule"))
            return self.compute(record["expression"], dict(zip(record["params"], args)), versions=record["dependencies"])
        return execute(tree.body, fields)


def panels(frame, columns):
    index = pd.MultiIndex.from_arrays([frame["timestamp"], frame["symbol"]], names=["timestamp", "symbol"])
    if not index.is_unique:
        raise ValueError("因子计算要求唯一面板索引，事件数据请先登记转换")
    result = {}
    for column in columns:
        panel = pd.Series(frame[column].array, index=index, copy=False).unstack("symbol").sort_index()
        if column in frame.attrs.get("classification_fields", ()):
            panel.attrs["classification"] = True
        result[column] = panel
    return result
