import json
import httpx
import pytest

from minermaster.llm import DeepSeek
from minermaster.research import Bandit, publish_round, retrieve_memory, retrieve_operator_memory
from minermaster.store import Workspace

def test_generated_primitive_semantics_and_formula_shape(tmp_path):
    import pandas as pd
    from minermaster.formula import Runtime, candidate_complexity

    store = Workspace(tmp_path)
    upward = {"event": "up", "lag": 1, "after": "down"}
    downward = {"event": "down", "lag": 1, "after": "up"}
    def proposal(name, rule):
        return dict(name=name, kernel="rolling_transition_rate", rule=rule)

    first = publish_round(store, "task", 1, [], [
        proposal("bounce_rate", upward), proposal("alias", upward), proposal("reversal_rate", downward),
    ], primitive_only=True)
    assert len(first["operators"]) == 2
    assert [row["name"] for row in first["rejected_operators"]] == ["alias"]
    second = publish_round(store, "task", 2, [], [proposal("new_alias", upward)], primitive_only=True)
    assert not second["operators"] and second["rejected_operators"]

    runtime = Runtime(store)
    version = {"bounce_rate": "task:round:1"}
    prices = pd.DataFrame({"a": [4., 3., 5., 6., 2., 4.], "b": [4., 3., 2., 1., 2., 1.]})
    rate = runtime.compute("bounce_rate(close, 3)", {"close": prices}, version)
    assert rate.iloc[2, 0] == 1 and rate.iloc[2, 1] == 0
    assert pd.isna(rate.iloc[3, 0])
    assert runtime.history("bounce_rate(close, 3)", version) == 2
    with pytest.raises(ValueError, match="窗口"):
        runtime.parse("bounce_rate(close, 2)", {"close"}, version)
    candidate_complexity("cs_rank(bounce_rate(close, 3))")
    for expression in ("close", "abs(ts_mean(close, 5))", "ts_mean(ts_mean(close, 3), 5)",
                       "cs_rank(1+2+3+4+5+6+7+8+close)"):
        with pytest.raises(ValueError, match="运算"):
            candidate_complexity(expression)



def test_stall_reallocation_retains_exploration():
    bandit = Bandit(["a", "b"])
    choices = []
    for _ in range(30):
        arm, scores = bandit.choose()
        choices.append(arm)
        bandit.observe(arm, 0 if arm == "a" else .8)
    assert choices.count("b") > choices.count("a") > 0


def test_cost_penalty_is_bounded_and_stalling_cannot_boost_negative_reward():
    bandit = Bandit(["fast", "slow"], stall_limit=1)
    assert bandit.observe("fast", .005658, cost=6.5) == .005658
    assert bandit.cost_penalty(30, .01) == pytest.approx(.005)
    assert bandit.cost_penalty(497, .01) < .01
    bandit = Bandit(["fast", "slow"], stall_limit=1)
    for name in bandit.arms:
        bandit.observe(name, -.01)
        bandit.arms[name]["stall"] = 0
    _, before = bandit.choose()
    bandit.arms["slow"]["stall"] = 1
    chosen, after = bandit.choose()
    assert chosen == "fast"
    assert after["slow"] < before["slow"]


def test_branch_mean_counts_scores_only_and_reallocates():
    b = Bandit(["a","b"], exploration=.1)
    assert b.observe("a", None) is None
    assert b.observe("a", .4, cost=500) == .4
    assert b.observe("a", .8) == pytest.approx(.6)
    assert b.observe("a", None) == pytest.approx(.6)
    assert b.arms["a"]["scored"] == 2 and b.arms["a"]["count"] == 4
    assert b.choose()[0] == "b"
    b.observe("b", .48)
    assert b.choose()[0] == "a"
    assert b.observe("a", 0) == pytest.approx(.4)
    assert b.choose()[0] == "b"


def test_round_idempotence_and_report_boundary(tmp_path):
    store = Workspace(tmp_path)
    memory = {"summary": "成交压力反转失败", "asset_class": "equity", "mode": "cross_sectional", "purpose": "selection_test"}
    op = {"name": "smooth", "expression": "ts_mean(x,2)", "params": ["x"]}
    one = publish_round(store, "task", 1, [memory], [op])
    two = publish_round(store, "task", 1, [memory], [op])
    assert one == two and len(store.list("memory")) == 1
    assert one["rho"] == .7 and one["operators"]
    assert store.get("operator", one["operators"][0])["publication"] == {
        "source": "minermaster", "task_id": "task", "round": 1}
    assert retrieve_memory(store, "成交压力", "equity", "cross_sectional")
    with pytest.raises(ValueError):
        publish_round(store, "task", 2, [{**memory, "purpose": "report_only"}], [])
    assert len(store.list("round")) == 1


def test_round_records_existing_operators_separately_from_new_definitions(tmp_path):
    store = Workspace(tmp_path)
    scope = {"lineage": ["dataset:example"], "start": "2024-01-01", "end": "2024-02-01"}
    round_record = publish_round(
        store, "task", 1, [{"purpose": "training", "summary": "tested"}],
        [{"name": "ts_mean"}, {"name": "blend_mean", "expression": "ts_mean(x,2)", "params": ["x"]},
         {"name": "bad", "expression": "ts_mean(close,2)", "params": ["x"]}],
        training_scope=scope, operator_references=["cs_rank@1"], tested_operators={"ts_mean@1": 2},
    )
    entry = store.get("operator_memory", round_record["id"])
    assert entry["referenced"] == ["cs_rank@1", "ts_mean@1"]
    assert entry["tested"] == {"ts_mean@1": 2}
    assert entry["published"] == ["blend_mean@task:round:1"]
    assert [item["name"] for item in round_record["rejected_operators"]] == ["bad"]
    assert len(store.list("memory")) == 1 and len(store.list("operator")) == 1
    assert retrieve_operator_memory(store, scope, {"blend_mean": "task:round:1"}) == [
        {key: entry[key] for key in ("tested", "referenced", "published")}]
    assert not retrieve_operator_memory(store, {**scope, "end": "2024-01-15"}, {})


def test_llm_replay_limits_calls_but_not_tokens(tmp_path, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "never-persist-this-key")
    result = {"hypothesis": "test", "branches": [{"name": "a", "expression": "close", "reason": "test"}]}
    response = {"choices": [{"message": {"content": json.dumps(result)}}], "usage": {"total_tokens": 42000}}
    store = Workspace(tmp_path)
    store.put("task", {"id": "task", "token_budget": 100})

    sizes = []
    def transport(request):
        payload = json.loads(request.content)
        assert "max_tokens" not in payload
        context = json.loads(payload["messages"][1]["content"])
        assert set(context) == {"idea", "fields", "operators"}
        assert context["operators"] == [{"name": "slope", "params": ["x"]}]
        assert b"LOCAL_FILE_SENTINEL" not in request.content
        sizes.append(len(request.content))
        return httpx.Response(200, json=response)

    with httpx.Client(transport=httpx.MockTransport(transport)) as client:
        llm = DeepSeek(store, "task", max_calls=2, client=client)
        for count in (1, 4000):
            record = {"name": "slope", "params": ["x"], "training_scope": {"lineage": ["LOCAL_FILE_SENTINEL"] * count}}
            assert llm.propose("成交压力" * 5000, ["close"], [record])["hypothesis"] == "test"
        with pytest.raises(ValueError, match="调用次数"):
            llm.propose("idea", ["close"], [])
    assert sizes[0] == sizes[1]
    assert {r["request_bytes"] for r in store.list("llm_call")} == {sizes[0]}
    assert store.get("task", "task")["llm_tokens"] == 84000
    assert store.get("task", "task")["llm_calls"] == 2
    assert "never-persist-this-key" not in json.dumps(store.list("llm_call"))


@pytest.mark.parametrize("case", ["network", "invalid_json", "length", "illegal_formula"])
def test_llm_failures_are_diagnosed(tmp_path, monkeypatch, case):
    from minermaster.formula import Runtime
    monkeypatch.setenv("DEEPSEEK_API_KEY", "never-persist-this-key")
    store = Workspace(tmp_path)
    def transport(request):
        if case == "network":
            raise httpx.ConnectError("unavailable", request=request)
        result = {"hypothesis": "test", "branches": [{"name": "a", "expression": "close.__class__" if case == "illegal_formula" else "close"}]}
        content = "{broken" if case == "invalid_json" else json.dumps(result)
        return httpx.Response(200, json={"choices": [{"finish_reason": "length" if case == "length" else "stop", "message": {"content": content}}], "usage": {"total_tokens": 20}})
    with httpx.Client(transport=httpx.MockTransport(transport)) as client:
        llm = DeepSeek(store, "failure-test", client=client)
        if case == "illegal_formula":
            result = llm.propose("idea", ["close"], [])
            with pytest.raises(ValueError):
                Runtime().parse(result["branches"][0]["expression"], {"close"})
        else:
            with pytest.raises(ValueError):
                llm.propose("idea", ["close"], [])
    assert len(store.list("llm_call")) == 1
    assert "never-persist-this-key" not in json.dumps(store.list("llm_call"))


def test_round_transaction_failure_rolls_back(tmp_path, monkeypatch):
    store = Workspace(tmp_path)
    original = store.put
    def fail(kind, body, db=None):
        if kind == "round":
            raise OSError("simulated manifest failure")
        return original(kind, body, db)
    monkeypatch.setattr(store, "put", fail)
    memory = {"summary": "evidence", "purpose": "selection_test"}
    operator = {"name": "smooth", "expression": "ts_mean(x,2)", "params": ["x"]}
    with pytest.raises(OSError):
        publish_round(store, "task", 1, [memory], [operator])
    assert not store.list("memory") and not store.list("operator") and not store.list("round")
def test_deepseek_collection_aliases_publish_distinct_operator_rules(tmp_path, monkeypatch):
    store = Workspace(tmp_path)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "replay")
    definitions = [{"name": "rolling_run_length", "kernel": "rolling_run_length",
                    "rule": {"direction": direction, "statistic": "longest"}} for direction in ("up", "down")]
    fixed = {"name": "rolling_mad", "kernel": "rolling_mad", "rule": {}}
    response = {"new_operator_candidates": definitions, "new operator_candidates": [definitions[0], fixed]}
    with httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(200, json={
        "choices": [{"message": {"content": json.dumps(response)}}]}))) as client:
        result = DeepSeek(store, "replay", client=client).propose("run", ["close"], [], focus="operator_exploration")
    assert result["operator_candidates"] == [*definitions, fixed]
    saved = publish_round(store, "replay", 1, [], result["operator_candidates"], primitive_only=True)
    assert len(saved["operators"]) == 3 and not saved["rejected_operators"]
    versions = {row["name"]: row["version"] for row in store.list("operator")}
    assert set(versions) == {"run_up_max", "run_down_max", "mad"}
    assert not publish_round(store, "replay", 2, [], definitions, primitive_only=True,
                             operator_versions=versions)["operators"]

