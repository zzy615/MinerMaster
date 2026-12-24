import pandas as pd
import pytest

from minermaster.demo import create_demo
from minermaster.research_input import prepare
from minermaster.research_run import independent_report
from minermaster.resources import Budget, Meter
from minermaster.store import Workspace
from minermaster.tasks import run_job


def research_fixture(tmp_path):
    workspace = Workspace(tmp_path / "w")
    demo = create_demo(workspace)
    config = {**demo["evaluation"], "train_end": "2024-01-26", "validation_start": "2024-02-01",
              "validation_end": "2024-02-24", "test_start": "2024-03-04", "test_end": "2024-03-28"}
    job = dict(dataset_id=demo["dataset"]["id"], engine="random", fields=["close", "volume"],
               evaluation=config, research={"horizons": [1, 3, 5], "fixed_horizon": 3},
               input_start="2024-01-01", max_candidates=1, status="queued")
    return workspace, job


def test_frozen_test_keeps_validation_and_admission_unchanged(tmp_path, monkeypatch):
    store, job = research_fixture(tmp_path)
    monkeypatch.setattr("minermaster.tasks.random_search", lambda *_: iter(["close"]))
    scope, raw = prepare(store, job)
    assert scope["phase"] == "training" and raw.timestamp.max() == pd.Timestamp("2024-01-26", tz="UTC")
    with pytest.raises(ValueError, match="冻结"):
        prepare(store, job, phase="test")
    task = store.put("task", job)
    run_job(str(store.root), task["id"])
    task = store.get("task", task["id"])
    assert task["status"] == "completed", task
    assert task["training_labels"]["scored_horizons"] == [1, 3, 5]
    assert task["training_labels"]["periods"]["5"]["excluded_boundary_bars"] == 6
    node = next(n for n in store.list("node") if n.get("factor_id") == task["result_ids"][0])
    assert set(node["training_horizon_scores"]) == {"1", "3", "5"}
    assert task["validation_plan"]["end"] == "2024-02-24"
    factor = store.get("factor", task["result_ids"][0])
    assert factor["report"]["purpose"] == "validation" and factor["freeze_id"]
    assert factor["report"]["config"]["holding_period"] == 3
    decisions = store.list("admission")
    report = independent_report(store, factor["id"], Meter(Budget(memory_mb=2048)))
    assert report["report"]["purpose"] == "independent_test"
    assert report["input_plan"]["end"] == "2024-03-28"
    assert report["independence"] == "independent"
    from minermaster.group_reports import compute_portfolio_comparison
    from minermaster.evaluation import backtest
    from minermaster.research_run import replay_frozen
    from dataclasses import replace

    meter = Meter(Budget(memory_mb=2048))
    comparison = compute_portfolio_comparison(store, factor["id"], report["id"], meter)
    assert comparison["position_mode"] == "long_only"
    frozen = store.get("frozen_research", factor["freeze_id"])
    _, signal, _, execution, cfg = replay_frozen(store, frozen, "test", meter)
    expected = backtest(signal.fillna(0), execution, replace(cfg, position_mode="long_only"), aligned=True)
    assert comparison["strategy"] == {key: value for key, value in expected.items()
                                      if key not in ("trades", "schedule_events")}
    assert comparison["strategy"]["pnl"] != report["report"]["strategy"]["pnl"]
    assert compute_portfolio_comparison(store, factor["id"], report["id"], meter) == comparison
    assert store.list("admission") == decisions
    assert store.get("factor", factor["id"]) == factor
    assert store.get("holdout_report", report["id"]) == report
    from minermaster.library import FactorLibrary
    with pytest.raises(ValueError, match="不得准入"):
        FactorLibrary(store)._check_report(report["report"])

    another = store.put("task", job)
    run_job(str(store.root), another["id"])
    second = store.get("task", another["id"])["result_ids"][0]
    assert independent_report(store, second, Meter(Budget(memory_mb=2048)))["independence"] == "retest"


def test_explicit_training_horizon_override():
    from minermaster.research_protocol import ResearchProtocol
    assert ResearchProtocol(horizons=(10, 2, 5)).training_horizons == (2, 5, 10)
    assert ResearchProtocol(horizons=(10, 2, 5), training_horizon=10).training_horizons == (10,)


def test_miner_requests_do_not_contain_research_data(tmp_path, monkeypatch):
    import httpx
    import json
    from minermaster.llm import DeepSeek

    store, job = research_fixture(tmp_path)
    job.update(engine="minermaster", idea="volume", max_candidates=4)
    job["research"]["tune_parameters"] = True
    monkeypatch.setenv("DEEPSEEK_API_KEY", "replay")
    store.put("memory", dict(asset_class="equity", mode="cross_sectional", purpose="training",
                             summary="TRAIN_SENTINEL", lineage=["FILE_SENTINEL"] * 4000,
                             start="2024-01-01", end="2024-01-15"))

    bodies = []
    def transport(request):
        context = json.loads(json.loads(request.content)["messages"][1]["content"])
        assert set(context) == {"idea", "fields", "operators"}
        assert all(set(op) == {"name", "params"} for op in context["operators"])
        for marker in (b"TRAIN_SENTINEL", b"FILE_SENTINEL", b"field_abs_ic", b"pearson_ic",
                       b"2024-01-26", b"2024-02-24", b"2024-03-28"):
            assert marker not in request.content
        bodies.append(request.content)
        result = dict(hypothesis="close", branches=[dict(name="a", expression="cs_rank(ts_mean(close, 4))",
                      economic_hypothesis={"mechanism": "短期反转", "field_roles": {"close": "价格锚"},
                                           "expected_direction": -1})],
                      research_summary={"economic_basis": "短期反转", "hypothesis": "滞后反转",
                                        "approaches": ["比较滚动窗口"], "next_steps": "测试时间稳定性"},
                      operator_candidates=[{"name": "price_mad", "kernel": "rolling_mad", "max_window": 24}])
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(result)}}]})

    with httpx.Client(transport=httpx.MockTransport(transport)) as client:
        monkeypatch.setattr("minermaster.tasks.DeepSeek",
                            lambda *args, **kwargs: DeepSeek(*args, client=client, **kwargs))
        previous = None
        for attempt in range(2):
            task = store.put("task", {**job, "rerun_of": previous})
            run_job(str(store.root), task["id"])
            task = store.get("task", task["id"])
            assert task["status"] == "completed", task
            previous = task["id"]
            factor = store.get("factor", task["result_ids"][0])
            tuning = factor["report"]["parameter_tuning"]
            assert tuning["source"] == "local" and len(tuning["trials"]) == 3
            assert factor["expression"] == tuning["selected_expression"]
            from minermaster.formula_display import factor_explanation
            explanation = factor_explanation(factor, {})
            assert explanation["hypothesis"]["mechanism"] == "短期反转"
            assert explanation["hypothesis"]["expected_direction"] == -1
            assert explanation["proposed_expression"] == tuning["baseline_expression"]
            assert explanation["final_direction"] == factor["report"]["config"]["direction"]
            assert store.get("node", explanation["source_node_id"])["factor_id"] == factor["id"]
            round_record = store.get("round", task["id"] + ":round:1")
            assert round_record["research_summary"]["status"] == "available"
            proposal = round_record["research_summary"]["proposals"][0]
            assert proposal["economic_basis"] == "短期反转"
            assert len(proposal["node_ids"]) and store.get("node", proposal["node_ids"][0])["task_id"] == task["id"]
            if attempt == 0:
                assert store.get("operator", round_record["operators"][0])["kernel"] == "rolling_mad"
            else:
                assert not round_record["operators"]
                assert round_record["rejected_operators"] or round_record["operator_memory"]["referenced"]
            before_test = len(bodies)
            independent_report(store, factor["id"], Meter(Budget(memory_mb=2048)))
            assert len(bodies) == before_test
    assert len(bodies) > 1


def test_v4_test_only_admission_and_holdout(tmp_path, monkeypatch):
    from minermaster.data_jobs import enqueue_frozen_test
    from minermaster.library import FactorLibrary
    from minermaster.research_run import evaluate

    store, job = research_fixture(tmp_path)
    job["research"]["version"] = 4
    job["evaluation"].update(report_start="2024-04-02", report_end="2024-04-08")
    monkeypatch.setattr("minermaster.tasks.random_search", lambda *_: iter(["close"]))

    def score(*args, **kwargs):
        report = evaluate(*args, **kwargs)
        if report["purpose"] == "admission_test":
            report["strategy"]["sharpe"] = .75
        return report

    monkeypatch.setattr("minermaster.research_run.evaluate", score)
    task = store.put("task", job)
    run_job(str(store.root), task["id"])
    task = store.get("task", task["id"])
    assert task["status"] == "completed", task
    factor = store.get("factor", task["result_ids"][0])
    frozen = store.get("frozen_research", factor["freeze_id"])
    assert factor["status"] == "candidate" and not store.list("admission")
    with pytest.raises(ValueError, match="冻结测试"):
        FactorLibrary(store).admit(factor["id"])
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=2) as workers:
        queued = list(workers.map(lambda _: enqueue_frozen_test(store, factor, frozen, enqueue=True), range(2)))
    assert {row["status"] for row in queued} == {"queued"} and len({row["id"] for row in queued}) == 1
    meter = lambda: Meter(Budget(memory_mb=2048))
    saved = independent_report(store, factor["id"], meter())
    assert saved["report"]["purpose"] == "admission_test"
    assert saved["input_plan"]["end"] == job["evaluation"]["test_end"]
    judged = store.get("factor", factor["id"])
    assert judged["status"] == "rejected"
    assert judged["decision"]["performance"]["sharpe"]["status"] == "failed"
    assert judged["decision"]["evidence_id"] == saved["id"]
    assert independent_report(store, factor["id"], meter()) == saved
    assert len(store.list("admission")) == 1
    report_only = independent_report(store, factor["id"], meter(), purpose="report_only")
    assert report_only["id"] != saved["id"] and report_only["report"]["purpose"] == "report_only"
    assert report_only["input_plan"]["end"] == job["evaluation"]["report_end"]
    assert store.get("factor", factor["id"]) == judged
    from minermaster.group_reports import compute_group_report
    group = compute_group_report(store, factor["id"], saved["id"], meter())
    assert group["purpose"] == "admission_test" and group["end"] == job["evaluation"]["test_end"]

    historical = store.put("task", {**job, "research": {**job["research"], "version": 3},
                                     "evaluation": {**job["evaluation"], "report_start": "", "report_end": ""}})
    run_job(str(store.root), historical["id"])
    record = store.get("factor", store.get("task", historical["id"])["result_ids"][0])
    record = store.put("factor", {**record, "status": "active"})
    supplement = independent_report(store, record["id"], meter(), purpose="backfill")
    assert supplement["evidence"]["pool"] == saved["evidence"]["pool"]
    assert store.get("factor", record["id"]) == record
def test_replay_adds_direction_and_trials_new_operator(tmp_path, monkeypatch):
    import httpx
    import json
    from minermaster.llm import DeepSeek

    store, job = research_fixture(tmp_path)
    job.update(engine="minermaster", idea="寻找不同价量机制", max_candidates=4, max_calls=3, rounds=2, stall_limit=1)
    job["research"]["version"] = 4
    monkeypatch.setenv("DEEPSEEK_API_KEY", "replay")
    monkeypatch.setattr("minermaster.tasks.panel_score", lambda *_: 0.)
    prime = {"name": "up_run", "kernel": "rolling_run_length",
             "rule": {"direction": "up", "statistic": "longest"}, "max_window": 20}

    def branch(name, expression):
        return {"name": name, "expression": expression, "economic_hypothesis":
                {"mechanism": name + "的经济解释", "expected_direction": -1, "field_roles": {"close": "价格输入"}}}

    first = branch("趋势", "cs_rank(ts_delta(close, 2))")
    extended = branch("趋势", "cs_rank(ts_delta(close, 4))")
    other = branch("量能", "cs_rank(ts_mean(volume, 2))")
    third = branch("连续性", "cs_rank(up_run(close, 3))")
    phases = []
    def transport(request):
        payload = json.loads(request.content)
        context = json.loads(payload["messages"][1]["content"])
        assert set(context) == {"idea", "fields", "operators"}
        assert not any(value in request.content for value in (b"training_abs_ic", b"2024-01-26", b"2024-03-04"))
        prompt = payload["messages"][0]["content"]
        result = {"hypothesis": "价量研究", "operator_candidates": ["ts_mean"], "branches": [first, extended, other]}
        if prompt.startswith("Prioritize one"):
            phases.append("supplement")
            result["operator_candidates"] = [prime]
        elif prompt.startswith("Include a branch"):
            phases.append("trial")
            description = next(row for row in context["operators"] if row["name"] == "up_run")
            assert description["rule"] == prime["rule"]
            result["operator_candidates"] = []
            result["branches"] = [first, third]
        else:
            phases.append("initial")
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(result)}}]})

    with httpx.Client(transport=httpx.MockTransport(transport)) as client:
        monkeypatch.setattr("minermaster.tasks.DeepSeek", lambda *a, **kw: DeepSeek(*a, client=client, **kw))
        task = store.put("task", job)
        run_job(str(store.root), task["id"])
        saved = store.get("task", task["id"])
        assert saved["status"] == "completed", saved.get("error")
        assert phases == ["initial", "supplement", "trial"]
        assert len(saved["result_ids"]) == 4
        events = [e for e in reversed(store.list("branch_event")) if e["task_id"] == task["id"]]
        assert len([e for e in events if e["action"] == "added"]) == 3
        paused = next(e for e in events if e["action"] == "paused")
        resumed = next(e for e in events if e["action"] == "resumed" and e["branch_id"] == paused["branch_id"])
        assert resumed["attempts"] == paused["attempts"] == 1
        assert resumed["total_reward"] == paused["total_reward"]
        rounds = [store.get("round", task["id"] + f":round:{n}") for n in (1, 2)]
        op_id = rounds[0]["operators"][0]
        assert rounds[0]["operator_exploration"]["supplemental"]
        assert rounds[1]["operator_memory"]["tested"][op_id] == 1
        factor = next(f for f in store.list("factor") if "up_run" in f["operator_versions"])
        proof = independent_report(store, factor["id"], Meter(Budget(memory_mb=2048)))
        assert proof["report"]["purpose"] == "admission_test"
        assert factor["economic_hypothesis"]["mechanism"] == "连续性的经济解释"
        assert phases == ["initial", "supplement", "trial"]

        limited = store.put("task", {**job, "max_calls": 1})
        run_job(str(store.root), limited["id"])
        limited = store.get("task", limited["id"])
        assert limited["status"] == "completed" and limited["llm_calls"] == 1
        assert limited["result_ids"] and phases[-1] == "initial"
        first_round = store.get("round", limited["id"] + ":round:1")
        assert first_round["operator_exploration"]["outcome"] == "no_new_operator"
        assert "预算" in first_round["operator_exploration"]["reason"]

def test_compact_frozen_replay_matches_full_universe_and_backtest(tmp_path):
    from minermaster.evaluation import evaluate, group_net_value
    from minermaster.formula import Runtime
    from minermaster.research_run import formula_values, replay_frozen, stage_panels

    store, job = research_fixture(tmp_path)
    days = pd.date_range("2024-01-01", periods=92, tz="UTC")
    rows = [{"timestamp": stamp, "symbol": name, "close": 8. + i * .05 + j + (i % (j + 3)) * .1,
             "volume": 20 + i, "open": 7. + i * .05 + j}
            for j, name in enumerate(["OLD", "A", "B", "C", "D"]) for i, stamp in enumerate(days)
            if name != "OLD" or i < 12]
    dataset = store.import_frame(pd.DataFrame(rows), dict(asset_class="equity", market="TEST", data_type="bars",
                                frequency="1d", source="fixture", timezone="UTC", timestamp_semantics="bar_close"),
                                {"timestamp": "timestamp", "symbol": "symbol"})
    job.update(dataset_id=dataset["id"], dataset_version=dataset["version"],
               fields=["close", "volume", "open"], warmup_bars=12)
    runtime = Runtime(store)
    definition = runtime.parse("ts_mean(cs_rank(close), 3)", job["fields"])
    frozen = store.put("frozen_research", dict(task=job, training_symbols=sorted(set(x["symbol"] for x in rows)), expression=definition.expression,
                       formula_id=definition.id, operator_versions=definition.versions))
    meter = Meter(Budget(memory_mb=1024))
    full, fields = stage_panels(store, job, "test", meter, freeze_id=frozen["id"])
    old_prices = fields["close"].loc["2024-01-01":]
    old_values = formula_values(runtime, definition, fields, fields["close"], meter).loc[old_prices.index]
    plan, value, prices, execution, cfg = replay_frozen(store, frozen, "test", meter)
    assert plan["symbols"] == full["symbols"] and "OLD" in prices.columns
    assert plan["columns"] == ["timestamp", "symbol", "close"]
    assert plan["materialized_rows"] < full["rows"] / 2
    assert plan["available_warmup_bars"] >= 2
    pd.testing.assert_frame_equal(value, old_values.loc[value.index])
    assert evaluate(value, prices, cfg, execution, aligned=True) == evaluate(old_values, old_prices, cfg, aligned=True)
    assert group_net_value(value, execution, cfg, meter, aligned=True) == group_net_value(
        old_values, old_prices, cfg, meter, aligned=True)

    ts_job = {**job, "evaluation": {**job["evaluation"], "mode": "time_series"}}
    ts_frozen = store.put("frozen_research", {**frozen, "task": ts_job, "id": "timeseries"})
    ts_plan, ts_value, ts_prices, ts_execution, ts_cfg = replay_frozen(store, ts_frozen, "test", meter)
    assert "materialized_range" not in ts_plan and ts_value.index[0] < pd.Timestamp(ts_cfg.train_end, tz="UTC")
    assert group_net_value(ts_value, ts_execution, ts_cfg, meter, aligned=True)


def test_daily_once(tmp_path):
    store, job = research_fixture(tmp_path)
    before, _ = prepare(store,job,materialize=False)
    plan, raw = prepare(store,job)
    assert plan["input_cache_hit"] and before["rows"] == plan["rows"]
    assert not list(store.path("cache").glob("l1-*.arrow"))
    again, cold = prepare(store,job)
    assert not again["input_cache_hit"]
    pd.testing.assert_frame_equal(raw,cold)
    prepare(store,job,materialize=False)
    changed, _ = prepare(store,{**job,"fields":["close"]})
    assert not changed["input_cache_hit"]
