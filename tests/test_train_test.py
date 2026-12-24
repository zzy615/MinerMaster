from dataclasses import replace

import pandas as pd
import pytest

from minermaster.evaluation import EvaluationConfig, ic_decay
from minermaster.research_protocol import ResearchProtocol, research_config


def test_two_phase_boundaries():
    config = EvaluationConfig(train_end="2023-06-30", test_start="2023-07-01", test_end="2023-12-31")
    protocol = ResearchProtocol(version=5)
    protocol.validate(config, "2023-01-01")
    with pytest.raises(ValueError):
        protocol.validate(replace(config, validation_start="2023-06-30"), "2023-01-01")
    with pytest.raises(ValueError):
        research_config({"evaluation": dict(vars(config), test_start=config.train_end),
                         "research": {"version": 5}, "input_start": "2023-01-01"})


def test_decay_is_marginal_and_uses_execution_delay():
    index = pd.date_range("2024-01-01", periods=6, tz="UTC")
    prices = pd.DataFrame([[10, 10, 10], [10, 10, 10], [10, 10, 10], [10, 20, 30],
                           [20, 30, 30], [100, 10, 1]], index=index)
    signal = pd.DataFrame([[1., 2., 3.]] * len(index), index=index)
    config = EvaluationConfig(train_end="2024-01-01", test_start="2024-01-02", test_end="2024-01-05")
    rows = ic_decay(signal, prices, config)["points"]
    assert rows[0]["periods"] == 2 and rows[0]["ic"] == pytest.approx(0)
    assert rows[1]["periods"] == 1 and rows[1]["ic"] == pytest.approx(-1)
    assert rows[2]["samples"] == 0 and rows[2]["ic"] is None
    prices.iloc[-1] *= 99
    assert ic_decay(signal, prices, config)["points"] == rows


def test_old_decay_replay_does_not_readmit(tmp_path, monkeypatch):
    from minermaster.research_run import independent_report, backfill_decay
    from minermaster.resources import Meter, Budget
    from minermaster.tasks import run_job
    from minermaster.demo import create_demo
    from minermaster.store import Workspace

    store = Workspace(tmp_path / "research")
    demo = create_demo(store)
    config = dict(demo["evaluation"], train_end="2024-01-25", validation_start="2024-01-26",
                  validation_end="2024-02-15", test_start="2024-02-20")
    monkeypatch.setattr("minermaster.tasks.random_search", lambda *_: iter(["close"]))
    task = store.put("task", dict(dataset_id=demo["dataset"]["id"], fields=["close"], engine="random",
                                  input_start="2024-01-01", research={"version": 4, "horizons": [1, 3]},
                                  evaluation=config, status="queued", max_candidates=1))
    run_job(str(store.root), task["id"])
    ident, = store.get("task", task["id"])["result_ids"]
    meter = Meter(Budget(memory_mb=2048))
    saved = independent_report(store, ident, meter)
    expected = saved["report"].pop("ic_decay")
    store.put("holdout_report", saved)
    decision = store.get("factor", ident)["decision"]
    assert backfill_decay(store, ident, meter) == ident
    assert store.get("ic_decay", ident)["data"] == expected
    assert store.get("factor", ident)["decision"] == decision
    assert "ic_decay" not in store.get("holdout_report", ident)["report"]
