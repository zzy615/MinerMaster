import time
from fastapi.testclient import TestClient
from minermaster.api import create_app


def test_local_job_budget_and_missing_risk_model(tmp_path):
    import time
    from minermaster.store import Workspace

    root = tmp_path / "work"
    store = Workspace(root)
    risk = store.put("dataset", {"data_type": "risk_exposure"})
    file = tmp_path / "small.csv"
    file.write_text("symbol,close\n000001,1234\n", encoding="utf-8")
    with TestClient(create_app(root, enable_coordinator=False), base_url="http://127.0.0.1") as client:
        limits = client.get("/api/local-data/budget").json()
        assert all(limits[key] is None for key in ("memory_mb", "scan_bytes", "output_bytes"))
        rejected = client.post("/api/data-jobs", json={
            "operation": "derive", "params": {}, "budget": {"memory_mb": 999999},
        })
        assert rejected.status_code == 422
        accepted = client.post("/api/data-jobs", json={
            "operation": "preview", "params": {"path": str(file)},
            "budget": {"scan_bytes": 6, "output_bytes": 1, "memory_mb": 999999},
        })
        assert accepted.status_code == 200
        assert accepted.json()["budget"]["memory_mb"] is None
        job_id = accepted.json()["id"]
        for _ in range(100):
            assert client.get("/api/health").json()["status"] == "ok"
            current = client.get(f"/api/data-jobs/{job_id}").json()
            if current["status"] in {"completed", "failed"}:
                break
            time.sleep(.05)
        assert current["status"] == "completed", current
        assert current["result"]["sample"][0]["symbol"] == "000001"
        invalid_risk = client.post("/api/factors/unused/attribution", json={"risk_dataset_ids": [risk["id"]]})
        assert invalid_risk.status_code == 422 and "模型" in invalid_risk.json()["detail"]
from minermaster.demo import create_demo
from minermaster.evaluation import EvaluationConfig, evaluate
from minermaster.formula import panels, Runtime
from minermaster.library import FactorLibrary
from minermaster.store import Workspace


def test_browser_api_flow(tmp_path):
    with TestClient(create_app(tmp_path), base_url="http://127.0.0.1") as client:
        assert client.get("/api/health").json()["status"] == "ok"
        assert client.post("/api/demo", headers={"origin": "https://external.example"}).status_code == 403
        csv = b"date,ticker,close\n2024-01-01,A,100\n2024-01-02,A,101\n"
        uploaded = client.post("/api/uploads?filename=local.csv", content=csv).json()
        assert uploaded["fields"][0]["name"] == "date"
        imported = client.post("/api/datasets/import", json={"upload_id": uploaded["upload_id"],
            "metadata": dict(asset_class="equity", market="test", data_type="bars", frequency="1d", source="local", timezone="UTC"),
            "mapping": {"date": "timestamp", "ticker": "symbol"}})
        assert imported.status_code == 200, imported.text
        imported_data = imported.json()
        imported_path = tmp_path / imported_data["path"]
        assert imported_path.is_dir()
        deleted = client.delete(f"/api/datasets/{imported_data['id']}")
        assert deleted.status_code == 200, deleted.text
        assert not imported_path.exists()
        assert not client.get("/api/datasets").json()
        demo = client.post("/api/demo").json()
        job = {"dataset_id": demo["dataset"]["id"], "engine": "random", "fields": ["close", "volume"],
               "evaluation": {**demo["evaluation"], "train_end": "2024-02-01", "validation_start": "2024-02-05",
                              "validation_end": "2024-03-11", "test_start": "2024-03-13"},
               "input_start": "2024-01-01", "max_candidates": 2, "token_budget": 1}
        bad = client.post("/api/tasks", json={**job, "evaluation": {**job["evaluation"], "execution_delay": 0}})
        assert bad.status_code == 422
        submitted = client.post("/api/tasks", json=job)
        assert submitted.status_code == 200, submitted.text
        assert "token_budget" not in submitted.json()
        task_id = submitted.json()["id"]
        assert client.delete(f"/api/datasets/{demo['dataset']['id']}").status_code == 422
        end = time.monotonic()+40
        while time.monotonic() < end:
            detail = client.get(f"/api/tasks/{task_id}").json()
            if detail["status"] in ("completed", "failed"):
                break
            time.sleep(.2)
        assert detail["status"] == "completed", detail
        assert detail["nodes"]
        brief = next(row for row in client.get("/api/tasks?summary=true").json() if row["id"] == task_id)
        assert brief["status"] == detail["status"] and brief["evaluation"] == {"mode": detail["evaluation"]["mode"]}
        assert brief["created_at"] == detail["created_at"] and brief["dataset_id"] == job["dataset_id"]
        assert brief["input_start"] == job["input_start"]
        assert brief["form_defaults"] == {name: detail["evaluation"][name] for name in (
            "train_end", "validation_start", "validation_end", "test_start", "test_end",
            "commission_bps", "slippage_bps", "cost_mode")}
        assert "input_plan" not in brief and "nodes" not in brief
        factors = client.get("/api/factors?engine=random").json()
        assert len(factors) == 2
        summaries = client.get("/api/factors?summary=true&engine=random").json()
        assert [row["id"] for row in summaries] == [row["id"] for row in factors]
        assert summaries[0]["metrics"] == {name: factors[0]["metrics"][name]
                                             for name in ("ic", "sharpe", "turnover", "fitness")}
        assert "source_plan" not in summaries[0]
        results = client.get(f"/api/tasks/{task_id}/results").json()
        assert len(results) == 2
        assert all(row["formula_display"]["math"].startswith("F = ") and
                   row["explanation"]["source"] == "mechanical" and "report" not in row for row in results)
        factor = client.get("/api/factors/"+factors[0]["id"]).json()
        assert next(row for row in results if row["id"] == factor["id"])["formula_display"] == factor["formula_display"]
        assert factor["report"]["config"]["groups"] == 5
        assert factor["decision"]["rho"] == .7
        assert client.get("/").status_code == 200
        assert factor["freeze_id"] and factor["report"]["purpose"] == "validation"
        assert client.get("/api/factors/"+factor["id"]+"/holdout").json()["report"] is None
        rerun = client.post(f"/api/tasks/{task_id}/rerun").json()
        assert rerun["rerun_of"] == task_id and rerun["dataset_version"] == detail["dataset_version"]


def test_report_only_not_admission_or_memory(tmp_path):
    store = Workspace(tmp_path)
    sample = create_demo(store)
    config = EvaluationConfig(**{**sample["evaluation"], "test_end": "2024-03-15", "report_start": "2024-03-20", "report_end": "2024-04-09"})
    prices = panels(store.read(sample["dataset"]["id"]), ["close"])["close"]
    definition = Runtime().parse("close", {"close"})
    candidate = FactorLibrary(store).archive(definition, prices, evaluate(prices, prices, config), "holdout-test", sample["dataset"])
    before = store.get("factor", candidate["id"])
    with TestClient(create_app(tmp_path, enable_coordinator=False), base_url="http://127.0.0.1") as client:
        response = client.post("/api/factors/"+candidate["id"]+"/holdout")
        assert response.status_code == 200, response.text
        assert response.json()["report"]["purpose"] == "report_only"
    assert store.get("factor", candidate["id"]) == before
    assert store.list("memory") == [] and store.list("admission") == []


def test_group_report_jobs_cache_and_holdout_isolation(tmp_path):
    store = Workspace(tmp_path)
    sample = create_demo(store)
    config = EvaluationConfig(**{**sample["evaluation"], "test_end": "2024-03-15",
                                 "report_start": "2024-03-20", "report_end": "2024-04-09"})
    prices = panels(store.read(sample["dataset"]["id"]), ["close"])["close"]
    definition = Runtime().parse("close", {"close"})
    factor = FactorLibrary(store).archive(definition, prices, evaluate(prices, prices, config), "group-test", sample["dataset"])
    url = f"/api/factors/{factor['id']}/group-report"

    def finished(client, response):
        assert response.is_success, response.text
        ident = response.json()["id"]
        for _ in range(250):
            job = client.get(f"/api/data-jobs/{ident}").json()
            if job["status"] not in {"queued", "running"}:
                break
            time.sleep(.05)
        assert job["status"] == "completed", job
        return job["result"]["report_id"]

    with TestClient(create_app(tmp_path, enable_coordinator=False), base_url="http://127.0.0.1") as client:
        normal = finished(client, client.post(url))
        assert client.get(url).json()["purpose"] == "selection_test"
        assert client.post(url).json() == {"status": "completed", "result": {"report_id": normal}}
        independent = client.post(f"/api/factors/{factor['id']}/holdout").json()["id"]
        holdout_url = f"{url}?holdout_id={independent}"
        assert finished(client, client.post(holdout_url)) != normal
        holdout = client.get(holdout_url).json()
        assert holdout["purpose"] == "report_only"
        assert holdout["curves"]["1"][1]["timestamp"].startswith("2024-03-20")
        assert len(holdout["curves"]) == 5
    assert store.get("factor", factor["id"]) == factor
    assert not store.list("admission")
def test_operator_trial_then_immutable_publish(tmp_path):
    with TestClient(create_app(tmp_path, enable_coordinator=False), base_url="http://127.0.0.1") as client:
        endpoint = "/api/operators/trial"
        body = {"name": "mad32", "version": "1", "params": ["x", "window"], "expression": "",
                "kernel": "rolling_mad", "max_window": 32}
        for invalid in [{"max_window": 0}, {"expression": "ts_lag(x,-1)"}, {"kernel": "unknown"}]:
            trial = client.post(endpoint, json={**body, **invalid}).json()
            assert not trial["passed"]
            assert client.post(f"{endpoint}/{trial['id']}/publish").status_code == 422
        trial = client.post(endpoint, json=body).json()
        assert trial["passed"] and trial["history"] == "window − 1"
        assert client.post(f"{endpoint}/{trial['id']}/publish").json()["status"] == "verified"
        assert any(op["id"] == "mad32@1" for op in client.get("/api/operators").json()["catalog"])
        edited = client.post(endpoint, json={**body, "max_window": 33}).json()
        assert client.post(f"{endpoint}/{edited['id']}/publish").status_code == 422
