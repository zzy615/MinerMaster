"""OpenAI-compatible DeepSeek transport with call limits and redacted failures."""
import json
import os

import httpx

from .config import Settings
from .primitives import RULE_KERNELS, primitive_spec


def normalize_hypothesis(item):
    raw = item.get("economic_hypothesis")
    if not isinstance(raw, dict):
        raise ValueError("分支缺少五段式研究假设")
    for key in ("observation", "knowledge", "justification", "specification", "formula"):
        value = raw.get(key)
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"研究假设缺少 {key}")
        raw[key] = value.strip()
    expression = item.setdefault("expression", raw["formula"])
    if not isinstance(expression, str) or expression.strip() != raw["formula"]:
        raise ValueError("研究假设公式和分支表达式不一致")
    item["expression"] = raw["formula"]
    raw["mechanism"] = raw["justification"]


def economic_hypothesis(proposal):
    raw = proposal.get("economic_hypothesis")
    if not isinstance(raw, dict):
        return None
    mechanism = raw.get("mechanism")
    if not isinstance(mechanism, str) or not mechanism.strip():
        return None
    roles = raw.get("field_roles")
    roles = roles if isinstance(roles, dict) else {}
    direction = raw.get("expected_direction")
    return {**{k:raw[k] for k in ("observation","knowledge","justification","specification","formula")
               if isinstance(raw.get(k), str)}, "mechanism": mechanism.strip()[:1200],
            "field_roles": {name: role.strip()[:240] for name, role in list(roles.items())[:16]
                            if isinstance(name, str) and name.isidentifier() and isinstance(role, str) and role.strip()},
            "expected_direction": direction if type(direction) is int and direction in (-1, 1) else None}


def network_failure(exc):
    cause = exc
    while cause is not None:
        if getattr(cause, "winerror", None) == 10013 or "[WinError 10013]" in str(cause):
            return "network_permission_denied", "本机运行环境禁止访问网络，请在允许联网的终端启动 MinerMaster"
        cause = cause.__cause__
    if isinstance(exc, httpx.TimeoutException):
        return "network_timeout", "连接或等待服务响应超时"
    if isinstance(exc, httpx.ProxyError):
        return "proxy_error", "代理连接失败，请检查本机代理配置"
    return "network_error", "无法连接配置的模型服务，请检查网络、DNS 或代理"


class DeepSeek:
    def __init__(self, store, task_id, max_calls=10, client=None):
        self.store, self.task_id = store, task_id
        self.settings = Settings.load()
        self.max_calls = max_calls
        self.calls, self.tokens = 0, 0
        self.client = client
        self.structured = False

    def propose(self, idea, fields, operators, *, focus="ideation", preferred_operators=()):
        if not isinstance(idea, str):
            raise ValueError("研究方案必须为文本")
        instructions = {
            "ideation": "",
            "operator_exploration": "Prioritize one genuinely new reusable primitive over catalog reuse. "
                                    "For this request branches may be an empty array. ",
            "new_operator_trial": "Include a branch using a rule-based primitive prioritized at the start of the supplied catalog. ",
        }
        preferred = set(preferred_operators)
        def order(item):
            name = str(item.get("name", "")) if isinstance(item, dict) else ""
            return name not in preferred, name
        def identifier(value):
            return isinstance(value, str) and len(value) <= 128 and value.isidentifier()
        signatures = []
        for record in sorted(operators, key=order):
            if not isinstance(record, dict) or not identifier(record.get("name")):
                continue
            params = record.get("params")
            if isinstance(params, (list, tuple)) and len(params) <= 16 and all(map(identifier, params)):
                signature = {"name": record["name"], "params": list(params)}
                if record.get("requires") == "industry":
                    signature["parameter_types"] = {"group": "industry classification field"}
                kernel = record.get("kernel")
                if kernel in RULE_KERNELS:
                    signature.update(kernel=kernel, rule=primitive_spec(kernel, record.get("rule")),
                                     max_window=record["max_window"])
                signatures.append(signature)
        context = {"idea": idea, "fields": sorted(set(filter(identifier, fields)))[:128],
                   "operators": signatures[:128]}
        messages = [{"role": "system", "content": instructions[focus] + "You are a formulaic factor researcher. Return only JSON with "
                     "hypothesis (string), branches (array of {name,reason,expression,parameter_variants,economic_hypothesis}), "
                     "For each branch first normalize the user's idea in Chinese into economic_hypothesis with mandatory "
                     "nonempty string fields: observation (observable historical pattern, population and timing; frame "
                     "unverified observations as hypotheses, never invent evidence), knowledge (specific financial theory "
                     "and its connection to this pattern), justification (why this predicts future returns, direction "
                     "and failure conditions), specification (measurable variables, parameter values, time units, window "
                     "selection rationale and point-in-time availability), formula (executable DSL identical to expression, "
                     "no LaTeX). Include field_roles and expected_direction in the same object. "
                     "field_roles maps field names to brief reasons and expected_direction is 1, -1 or null. "
                     "research_summary (object with economic_basis, hypothesis, approaches, next_steps), "
                     "operator_references (array of existing catalog names such as ts_mean), and "
                     "operator_candidates (use this exact JSON key; array of {name,kernel,max_window,rule}). "
                     "Use a distinct descriptive name for each operator, separate from its kernel name. "
                     "Propose distinct new primitive "
                     "semantics when they support the hypothesis. For kernel rolling_transition_rate, rule is "
                     "{event: up|down|flat, lag: integer 1..8, after: any|up|down|flat}. It counts event frequency "
                     "within x's trailing window, optionally conditional on the prior lag transition. "
                     "It needs window > lag for after=any, otherwise window > 2*lag. "
                     "rolling_run_length accepts {direction:up|down|flat,statistic:longest|trailing}. "
                     "rolling_drawdown accepts {statistic:maximum|current} for ratios on positive inputs. "
                     "rolling_mad and rolling_max_age accept no rule. Do not propose aliases, repeated rules, "
                     "composite expressions or code as primitives. Reuse catalog names via references; "
                     "new proposed operators become available only once published in a future catalog. "
                     "A parameter variant has parameters keyed by numeric constant index (0-based, breadth-first), "
                     "e.g. {\"parameters\":{\"0\":10}}. Propose at most two parameter variants per branch. "
                     "Branch expressions must use provided fields/operators, numeric constants and + - * /. "
                     "Historical ts windows must be positive integer constants. Use comparisons only in condition parameters. "
                     "Use industry fields only as the group argument of a supplied group operator. "
                     "clip bounds must be ordered numeric constants. Each formula needs 2–8 operator calls "
                     "and arithmetic operations in total, with at least two distinct operator kinds other "
                     "than neg and abs. Limit operator depth to six and numeric parameters to four. "
                     "Do not repeat structures by changing windows, sign or operand order. Use parameter_variants "
                     "for tuning windows. Prefer different mechanisms and operator families. Do not propose "
                     "multiple transition primitives differing only by lag. Use complementary operators and economically distinct hypotheses "
                     "across at least two branches. Use recently published operators when relevant. "
                     "Do not use Python attributes, indexing or imports. "
                     "Do not modify admission thresholds or claim unevaluated performance."},
                    {"role": "user", "content": json.dumps(context, ensure_ascii=False)}]
        def validate(result):
            operator_only = focus == "operator_exploration"
            if operator_only:
                result.setdefault("hypothesis", "")
                result.setdefault("branches", [])
            if (not isinstance(result.get("hypothesis"), str) or not isinstance(result.get("branches"), list)
                    or not (operator_only or result["branches"])):
                raise ValueError("LLM 结构化响应缺少假设或分支")
            for item in result["branches"]:
                if isinstance(item, dict) and (self.structured or isinstance(item.get("economic_hypothesis"),dict)
                                              and "formula" in item["economic_hypothesis"]):
                    normalize_hypothesis(item)
                if not isinstance(item, dict) or not isinstance(item.get("name"), str) or not isinstance(item.get("expression"), str):
                    raise ValueError("LLM 分支格式无效")
            proposals = []
            for key in ("operator_candidates", "new_operator_candidates", "new operator_candidates"):
                entries = result.get(key, [])
                for value in entries if isinstance(entries, list) else [entries]:
                    if value not in proposals:
                        proposals.append(value)
            result["operator_candidates"] = proposals
            if not isinstance(result.get("operator_references", []), list):
                raise ValueError("LLM operator_references 必须是列表")

        return self._request(messages, validate, focus)

    def _request(self, messages, validate, phase):
        if self.calls >= self.max_calls:
            raise ValueError("LLM 调用次数预算耗尽")
        key = os.getenv(self.settings.llm_key_env)
        if not key:
            raise ValueError(f"缺少环境变量 {self.settings.llm_key_env}")
        payload = {"model": self.settings.llm_model, "messages": messages, "response_format": {"type": "json_object"},
                   "thinking": {"type": "disabled"}, "temperature": .7}
        request_body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self.calls += 1
        record = {"task_id": self.task_id, "request": payload, "key_env": self.settings.llm_key_env,
                  "url": self.settings.llm_url, "call_number": self.calls, "phase": phase,
                  "request_bytes": len(request_body)}
        record["status"] = "in_flight"
        record = self.store.put("llm_call", record)
        own = self.client is None
        client = self.client or httpx.Client(timeout=90)
        try:
            response = client.post(self.settings.llm_url.rstrip("/") + "/chat/completions",
                                   headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"},
                                   content=request_body)
            if not response.is_success:
                raise ValueError(f"LLM 服务返回 HTTP {response.status_code}")
            body = response.json()
            usage = body.get("usage") or {}
            used = usage.get("total_tokens")
            if type(used) is int and used > 0:
                self.tokens += used
            content = body["choices"][0]["message"]["content"]
            finish = body["choices"][0].get("finish_reason", "stop")
            record.update(response=content, usage=usage, status="received", finish_reason=finish,
                          served_model=body.get("model"), system_fingerprint=body.get("system_fingerprint"))
            if finish == "length":
                raise ValueError("模型服务截断了输出，未收到完整公式")
            result = json.loads(content)
            if not isinstance(result, dict):
                raise ValueError("LLM 响应须为 JSON 对象")
            validate(result)
            record["status"] = "valid"
            return result
        except httpx.RequestError as exc:
            reason, detail = network_failure(exc)
            message = f"LLM 网络调用失败：{detail}"
            record.update(status="failed", error=message, error_code=reason)
            raise ValueError(message) from exc
        except Exception:
            record["status"] = "invalid_response"
            record["error"] = "服务或响应格式校验失败"
            raise
        finally:
            self.store.put("llm_call", record)
            try:
                with self.store.connect(immediate=True) as db:
                    task = self.store.get("task", self.task_id, db)
                    task.update(llm_calls=self.calls, llm_tokens=self.tokens)
                    self.store.put("task", task, db)
            except KeyError:
                pass
            if own:
                client.close()
