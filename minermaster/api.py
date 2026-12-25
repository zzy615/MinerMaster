"""Local HTTP API; compute work runs outside the request process."""
from contextlib import asynccontextmanager
from pathlib import Path
import importlib.util
import json
import os
from urllib.parse import urlsplit
from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool
from pydantic import BaseModel, ConfigDict, Field, model_validator
import pandas as pd
from .config import Settings
from .connectors import CAPABILITIES, DataSourceError, acquire
from .demo import create_demo
from .evaluation import barra_attribution, restore_drawdown
from .formula import BUILTINS, ENGINE_OPERATORS, Runtime, operator_catalog
from .formula_display import describe_formula, factor_explanation
from .group_reports import group_report_input
from .library import FactorLibrary
from .store import Workspace, uid
from .tasks import Coordinator, ENGINES
from .data_jobs import DataJobs, enqueue_frozen_test
from .local_data import Discovery, file_format
from .resources import Budget, MIB, ResourcePool


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ImportInput(Input):
    path: str = ""
    upload_id: str = ""
    metadata: dict
    mapping: dict[str, str]


class AcquireInput(Input):
    source: str
    symbol: str
    start: str
    end: str
    frequency: str = "1d"
    asset_class: str
    market: str


class JobInput(Input):
    dataset_id: str
    dataset_version: str | None = None
    l1: dict | None = None
    auxiliary_sources: list[dict] = Field(default_factory=list)
    fundamental: dict | None = None
    engine: str
    fields: list[str]
    symbols: list[str] | None = None
    input_start: str | None = None
    all_symbols: bool = False
    warmup_bars: int | None = Field(default=None, ge=0, le=100000)
    evaluation: dict
    research: dict = Field(default_factory=dict)
    idea: str = ""
    max_candidates: int = Field(default=10, ge=1, le=10000)
    time_budget: int = Field(default=300, ge=1)
    memory_mb: int = Field(default=2048, ge=128)
    max_calls: int = Field(default=10, ge=1)
    seed: int = 0
    rounds: int = Field(default=2, ge=1)
    depth: int = Field(default=3, ge=1, le=8)
    population: int = Field(default=30, ge=5)
    generations: int = Field(default=2, ge=1)
    epochs: int = Field(default=10, ge=1)
    exploration: float = Field(default=1.4, gt=0)
    stall_limit: int = Field(default=3, ge=1)
    active_branch_limit: int = Field(default=6, ge=1, le=32)
    stall_penalty: float = Field(default=.5, gt=0, le=1)
    screen_blocks: int = Field(default=4, ge=3, le=4)
    reward_cost_weight: float = Field(default=.01, ge=0)

    @model_validator(mode="before")
    @classmethod
    def ignore_legacy_token_budget(cls, value):
        if isinstance(value, dict) and "token_budget" in value:
            return {key: item for key, item in value.items() if key != "token_budget"}
        return value


class OperatorTrialInput(Input):
    name: str
    expression: str
    params: list[str]
    version: str
    dependencies: dict[str, str] = Field(default_factory=dict)
    rows: int = 128
    kernel: str | None = None
    max_window: int = 252


def create_app(root=None, enable_coordinator=True):
    @asynccontextmanager
    async def lifespan(app):
        app.state.store = Workspace(root or Settings.load().workspace)
        pool = ResourcePool(limit_mb=Settings.load().worker_memory_limit_mb)
        app.state.coordinator = Coordinator(app.state.store, resource_pool=pool) if enable_coordinator else None
        app.state.data_jobs = DataJobs(app.state.store, pool)
        app.state.discovery = {}
        try:
            yield
        finally:
            app.state.data_jobs.close()
            for cursor in app.state.discovery.values():
                cursor.close()
            if app.state.coordinator:
                app.state.coordinator.close()
    application = FastAPI(title="MinerMaster", version="0.1.0", lifespan=lifespan)

    @application.middleware("http")
    async def local_origin(request: Request, call_next):
        allowed = {"127.0.0.1", "localhost", "::1"}
        host = urlsplit("http://" + request.headers.get("host", "")).hostname
        origin = request.headers.get("origin")
        if host not in allowed or (origin and urlsplit(origin).hostname not in allowed):
            return JSONResponse(status_code=403, content={"detail": "仅允许本机工作台访问"})
        return await call_next(request)

    @application.exception_handler(ValueError)
    async def invalid(request, exc):
        return JSONResponse(status_code=422, content={"detail": str(exc)})

    @application.exception_handler(KeyError)
    async def missing(request, exc):
        return JSONResponse(status_code=404, content={"detail": str(exc)})

    @application.exception_handler(OSError)
    async def file_error(request, exc):
        return JSONResponse(status_code=422, content={"detail": f"文件操作失败: {exc}"})

    @application.exception_handler(DataSourceError)
    async def source_error(request, exc):
        return JSONResponse(status_code=502, content={"detail": str(exc), "category": exc.category})

    @application.get("/api/health")
    def health():
        return {"status": "ok", "version": "0.1.0"}

    @application.get("/api/status")
    def status(request: Request):
        store, settings = request.app.state.store, Settings.load()
        with store.connect() as db:
            counts = dict(db.execute("SELECT kind, count(*) FROM records WHERE kind IN ('dataset', 'task', 'factor') GROUP BY kind"))
            active = db.execute("""SELECT count(*) FROM records WHERE kind='factor'
                                  AND json_extract(body, '$.status')='active'""").fetchone()[0]
        return {"datasets": counts.get("dataset", 0), "tasks": counts.get("task", 0),
                "factors": counts.get("factor", 0), "active_factors": active, "rho": .7,
                "llm": {"model": settings.llm_model, "configured": bool(os.getenv(settings.llm_key_env))}}

    @application.get("/api/sources")
    def sources():
        return CAPABILITIES

    @application.get("/api/engines")
    def engines():
        supported = {engine: list(names) for engine, names in ENGINE_OPERATORS.items()}
        supported["minermaster"].append("verified_custom_operators")
        return [{"id": name, "available": name not in ("gplearn", "alphaforge") or bool(importlib.util.find_spec("gplearn" if name == "gplearn" else "torch")),
                 "implementation": "independent-paper-based" if name == "alphaforge" else name,
                 "operators": supported[name], "data_types": ["bars", "financials"] + (["orderbook"] if name == "minermaster" else []),
                 "input_model": "bounded_in_memory_panel", "checkpoint": False} for name in ENGINES]

    @application.get("/api/datasets")
    def datasets(request: Request):
        return request.app.state.store.list("dataset")

    @application.delete("/api/datasets/{ident}")
    def delete_dataset(ident: str, request: Request):
        return request.app.state.store.delete_dataset(ident)

    @application.get("/api/datasets/{ident}/storage")
    def storage(ident: str, request: Request, offset: int = 0):
        if offset < 0:
            raise ValueError("清单偏移不能为负")
        from .ingestion import effective_source
        store = request.app.state.store
        dataset = store.get("dataset", ident)
        shards = dataset.get("shards", [])
        sources = dataset.get("source_files", []) if dataset.get("storage_mode") == "external" else []
        resolved = []
        for source in sources[offset:offset + 50]:
            current = effective_source(store, ident, source)
            try:
                stat = Path(current["path"]).stat()
                available = stat.st_size == current["size"] and stat.st_mtime_ns == current["mtime_ns"]
            except OSError:
                available = False
            resolved.append({"path": current["path"], "integrity": current["integrity"],
                             "status": "stat_matches" if available else "unavailable"})
        return {"mode": dataset.get("storage_mode", "legacy"), "path": str(store.path(dataset["path"])),
                "external": resolved, "shards": shards[offset:offset + 50],
                "total_sources": len(sources), "total_shards": len(shards)}

    @application.get("/api/local-data/budget")
    def local_budget(request: Request):
        from .research_input import RESEARCH_SCAN_BYTES
        pool = request.app.state.data_jobs.pool
        return {**Budget.for_local_read().effective(), "import_seconds": None, "shared_memory_mb": pool.limit_mb,
                "research_default_memory_mb": pool.available_limit_mb(), "research_scan_bytes": RESEARCH_SCAN_BYTES}

    @application.post("/api/local-data/discover")
    def discover(payload: dict, request: Request):
        cursors = request.app.state.discovery
        ident = payload.get("cursor")
        if ident:
            cursor = cursors[ident]
        else:
            if len(cursors) >= 8:
                raise ValueError("请先完成或关闭其他目录扫描")
            ident, cursor = uid(), Discovery(payload["path"])
            cursors[ident] = cursor
        result = cursor.page()
        if not result["has_more"]:
            cursors.pop(ident, None)
        return {**result, "cursor": ident if result["has_more"] else None}

    @application.delete("/api/local-data/discover/{ident}")
    def close_discovery(ident: str, request: Request):
        cursor = request.app.state.discovery.pop(ident, None)
        if cursor:
            cursor.close()
        return {"status": "closed"}

    @application.post("/api/data-jobs")
    def submit_data_job(payload: dict, request: Request):
        return request.app.state.data_jobs.submit(payload["operation"], payload["params"], payload.get("budget"))

    @application.get("/api/data-jobs/{ident}")
    def data_job(ident: str, request: Request):
        return request.app.state.store.get("data_job", ident)

    @application.post("/api/data-jobs/{ident}/cancel")
    def cancel_data_job(ident: str, request: Request):
        return request.app.state.data_jobs.cancel(ident)

    @application.post("/api/data-jobs/{ident}/retry")
    def retry_data_job(ident: str, request: Request):
        return request.app.state.data_jobs.retry(ident)

    @application.post("/api/datasets/preview")
    def data_preview(payload: dict, request: Request):
        jobs = request.app.state.data_jobs
        job = jobs.submit("preview", {"path": payload["path"]})
        return jobs.wait(job["id"])

    @application.post("/api/uploads")
    async def upload(request: Request, filename: str):
        suffix = "." + file_format(filename)
        store, ident = request.app.state.store, uid()
        relative = f"staging/{ident}{suffix}"
        path = store.path(relative)
        size = 0
        try:
            with path.open("wb") as output:
                async for chunk in request.stream():
                    size += len(chunk)
                    if size > 8 * MIB:
                        raise ValueError("上传超过 8 MiB，请使用本机路径及分批转换")
                    output.write(chunk)
            jobs = request.app.state.data_jobs
            job = await run_in_threadpool(jobs.submit, "preview", {"path": str(path)})
            sample = await run_in_threadpool(jobs.wait, job["id"])
            store.put("upload", {"id": ident, "path": relative})
            return {"upload_id": ident, **sample}
        except BaseException:
            path.unlink(missing_ok=True)
            raise

    @application.post("/api/datasets/import")
    def import_data(payload: ImportInput, request: Request):
        store = request.app.state.store
        if bool(payload.path) == bool(payload.upload_id):
            raise ValueError("请选择本地路径或上传文件之一")
        filename = payload.path or store.path(store.get("upload", payload.upload_id)["path"])
        return store.import_file(filename, payload.metadata, payload.mapping)

    @application.post("/api/datasets/acquire")
    def acquire_data(payload: AcquireInput, request: Request):
        return acquire(request.app.state.store, **payload.model_dump())

    @application.post("/api/demo")
    def demo(request: Request):
        return create_demo(request.app.state.store)

    @application.post("/api/datasets/{ident}/derive")
    def derive(ident: str, payload: dict, request: Request):
        jobs = request.app.state.data_jobs
        job = jobs.submit("derive", {**payload, "dataset_id": ident})
        return jobs.wait(job["id"])

    @application.get("/api/operators")
    def operators(request: Request):
        from .alpha_sources import ALIASES, SOURCES
        store = request.app.state.store
        custom = store.list("operator")
        aliases = [{"source": source, "alias": name, "operator": target, "disposition": status,
                    "locations": locations, "note": note}
                   for source, name, target, status, locations, note in ALIASES]
        return {"builtins": BUILTINS, "custom": custom,
                "public_sources": SOURCES, "source_aliases": aliases,
                "catalog": [row for row in operator_catalog(store, custom)
                            if row["category"] != "custom" or row.get("kernel")]}

    @application.get("/api/similarity/{kind}")
    def similarity_view(kind: str, request: Request, snapshot: str = "", row: int = 0,
                        col: int = 0, size: int = 16, anchor: str = ""):
        from .similarity_view import operator_block
        if kind == "operators":
            return operator_block(operators(request)["catalog"], snapshot, row, col, size)
        if kind == "factors":
            return FactorLibrary(request.app.state.store).correlation_block(snapshot, row, col, size, anchor)
        raise ValueError("未知矩阵")

    @application.post("/api/operators/trial")
    def operator_trial(payload: OperatorTrialInput, request: Request):
        from .operator_trials import trial_operator
        return trial_operator(request.app.state.store, **payload.model_dump())

    @application.post("/api/operators/trial/{ident}/publish")
    def operator_publish(ident: str, request: Request):
        from .operator_trials import publish_trial
        return publish_trial(request.app.state.store, ident)

    @application.get("/api/training-candidates")
    def training_candidates(request: Request):
        with request.app.state.store.connect() as db:
            rows = db.execute("""
                SELECT json_remove(c.body,'$.symbols','$.values_path'),
                       json_extract(f.body,'$.expression'), json_extract(d.body,'$.name')
                FROM records c LEFT JOIN records f ON f.kind='factor' AND f.id=c.id
                LEFT JOIN records d ON d.kind='dataset' AND d.id=json_extract(c.body,'$.dataset')
                WHERE c.kind='training_candidate' AND json_extract(c.body,'$.state') IN ('active','superseded')
                ORDER BY c.rowid DESC
            """)
            return [dict(json.loads(body), expression=expr, dataset_name=name) for body,expr,name in rows]

    @application.get("/api/tasks")
    def tasks(request: Request, summary: bool = False):
        store = request.app.state.store
        with store.connect() as db:
            if summary:
                fields = {name: "$." + name for name in (
                    "id", "engine", "status", "error", "queue_reason", "completed_candidates", "max_candidates",
                    "created_at", "idea", "dataset_id", "input_start")}
                defaults = {name: "$.evaluation." + name for name in (
                    "train_end", "validation_start", "validation_end", "test_start", "test_end",
                    "commission_bps", "slippage_bps", "cost_mode")}
                records = store.project("task", {**fields, **defaults, "mode": "$.evaluation.mode"}, db)
                for record in records:
                    record["evaluation"] = {"mode": record.pop("mode")}
                    record["form_defaults"] = {key: record.pop(key) for key in defaults}
            else:
                records = store.list("task", db)
            latest = {}
            for ident, status in db.execute("""
                SELECT json_extract(body,'$.params.factor_id'), json_extract(body,'$.status')
                FROM records WHERE kind='data_job' AND json_extract(body,'$.operation')='holdout'
                AND json_extract(body,'$.params.purpose') IS NULL ORDER BY rowid DESC
            """):
                latest.setdefault(ident, status)
            progress = {}
            for ident, task_id, status in db.execute("""
                SELECT id, json_extract(body,'$.task_id'), json_extract(body,'$.status')
                FROM records WHERE kind='factor' AND json_extract(body,'$.admission_mode')='test'
            """):
                counts = progress.setdefault(task_id, {"pending": 0, "failed": 0, "judged": 0})
                key = ("judged" if status != "candidate" else
                       "failed" if latest.get(ident) in {"failed", "cancelled", "interrupted"} else "pending")
                counts[key] += 1
        return [{**record, "test_progress": progress.get(record["id"])} for record in records]

    @application.post("/api/tasks")
    def submit(payload: JobInput, request: Request):
        job = payload.model_dump()
        if "memory_mb" not in payload.model_fields_set:
            job.pop("memory_mb")
        return request.app.state.coordinator.submit(job)

    @application.get("/api/tasks/{ident}")
    def task_detail(ident: str, request: Request):
        store = request.app.state.store
        kinds = {"nodes": "node", "schedule": "schedule", "rounds": "round", "branch_events": "branch_event",
                 "training": "search_training", "experience": "memory"}
        with store.connect() as db:
            record = store.get("task", ident, db)
            for section, kind in kinds.items():
                record[section] = [json.loads(body) for (body,) in db.execute("""
                    SELECT body FROM records WHERE kind=? AND json_extract(body,'$.task_id')=?
                    ORDER BY rowid DESC""", (kind, ident))]
        return record

    @application.post("/api/tasks/{ident}/cancel")
    def cancel(ident: str, request: Request):
        return request.app.state.coordinator.cancel(ident)

    def present_formula(runtime, factor):
        expression = factor["expression"]
        versions = factor.get("operator_versions") or {}
        from .industry import categorical_fields
        sources = (factor.get("source_plan") or {}).get("auxiliary_sources", [])
        display = describe_formula(runtime, expression, factor.get("fields") or [], versions,
                                   categorical=categorical_fields(sources))
        if factor.get("fundamental"):
            for item in display.get("operators", []):
                if item["name"] == "div":
                    item["description"] = "财报研究中分母为零或缺失时结果无效，不进入截面。"
        return {"formula_display": display, "explanation": factor_explanation(factor, display)}

    @application.get("/api/tasks/{ident}/results")
    def task_results(ident: str, request: Request):
        store = request.app.state.store
        runtime = Runtime(store)
        results = []
        with store.connect() as db:
            task = store.get("task", ident, db)
            for factor_id in task.get("result_ids", []):
                row = db.execute("""
                    SELECT json_remove(body, '$.report', '$.symbols'), json_extract(body, '$.report.config.direction')
                    FROM records WHERE kind='factor' AND id=?""", (factor_id,)).fetchone()
                if not row:
                    continue
                factor = json.loads(row[0])
                factor["report"] = {"config": {"direction": row[1]}}
                state, decay = "historical", None
                if factor.get("freeze_id"):
                    saved = db.execute(
                        "SELECT json_extract(body,'$.report.ic_decay') FROM records WHERE kind='holdout_report' AND id=?",
                        (factor["freeze_id"],)).fetchone()
                    state = "available" if saved else "pending"
                    if saved:
                        decay = json.loads(saved[0]) if saved[0] else (store.find("ic_decay", factor["freeze_id"], db) or {}).get("data")
                    if state == "pending":
                        job = db.execute("""
                            SELECT json_extract(body,'$.status') FROM records
                            WHERE kind='data_job' AND json_extract(body,'$.operation')='holdout'
                            AND json_extract(body,'$.params.factor_id')=?
                            AND json_extract(body,'$.params.purpose') IS NULL
                            ORDER BY rowid DESC LIMIT 1""", (factor_id,)).fetchone()
                        if job:
                            state = job[0]
                results.append({key: factor.get(key) for key in ("id", "expression", "operator_versions", "status", "fundamental")}
                               | {"test_status": state, "ic_decay": decay, "training_choice": factor.get("training_choice")} | present_formula(runtime, factor))
        return results

    @application.post("/api/factors/{ident}/ic-decay")
    @application.get("/api/factors/{ident}/ic-decay")
    def decay_status(ident: str, request: Request):
        store = request.app.state.store
        factor = store.get("factor", ident)
        saved = store.get("holdout_report", factor["freeze_id"])
        data = saved["report"].get("ic_decay") or (store.find("ic_decay", saved["id"]) or {}).get("data")
        if data:
            return {"data": data}
        params = {"factor_id": ident, "holdout_id": saved["id"]}
        if request.method == "POST":
            jobs = request.app.state.data_jobs
            task = store.get("task", factor["task_id"])
            budget = {"memory_mb": min(task.get("memory_mb", 2048), jobs.pool.limit_mb),
                      "seconds": task.get("time_budget", 300)}
            return {"job": jobs.submit("ic_decay", params, budget)}
        return {"job": next((job for job in store.list("data_job") if job["operation"] == "ic_decay"
                             and job["params"] == params), None)}

    @application.post("/api/tasks/{ident}/rerun")
    def rerun(ident: str, request: Request):
        store = request.app.state.store
        original = store.get("task", ident)
        dataset = store.get("dataset", original["dataset_id"])
        if dataset["version"] != original["dataset_version"]:
            raise ValueError("原始数据版本不一致，不能静默重跑")
        job = {key: value for key, value in original.items() if key in JobInput.model_fields}
        if original.get("memory_policy") == "auto":
            job.pop("memory_mb", None)
        job.update(rerun_of=ident, operator_versions=original.get("operator_versions", {}))
        if original.get("stock_universe"):
            job["stock_universe"] = original["stock_universe"]
        if original["engine"] == "random":
            job["search_version"] = original.get("search_version", 1)
        return request.app.state.coordinator.submit(job)

    @application.get("/api/factors")
    def factors(request: Request, status: str = "", engine: str = "", mode: str = "",
                asset_class: str = "", task_id: str = "", summary: bool = False):
        filters = dict(status=status, engine=engine, mode=mode, asset_class=asset_class, task_id=task_id)
        store = request.app.state.store
        with store.connect() as db:
            if summary:
                fields = {name: "$." + name for name in (
                    "id", "task_id", "asset_class", "mode", "expression", "engine", "status", "freeze_id")}
                metrics = {"ic": "$.report.ic", **{name: "$.report.strategy." + name
                           for name in ("sharpe", "turnover", "fitness")}}
                records = store.project("factor", {**fields, **metrics}, db)
            else:
                records = store.list("factor", db)
            tests = {ident: dict(ic=ic, sharpe=sharpe, turnover=turnover, fitness=fitness)
                     for ident, ic, sharpe, turnover, fitness in db.execute("""
                         SELECT id, json_extract(body,'$.report.ic'), json_extract(body,'$.report.strategy.sharpe'),
                                json_extract(body,'$.report.strategy.turnover'), json_extract(body,'$.report.strategy.fitness')
                         FROM records WHERE kind='holdout_report'
                         AND json_extract(body,'$.report.purpose') IN ('independent_test','admission_test')
                     """)}
        if summary:
            return [{**{name: f[name] for name in fields}, "metrics": {name: f[name] for name in metrics},
                     "test_metrics": tests.get(f["freeze_id"])} for f in records
                    if all(not v or f.get(k) == v for k, v in filters.items())]
        hidden = ("trades", "schedule_events", "pnl", "costs", "daily_returns", "daily_turnover")
        return [{k: v for k, v in f.items() if k != "report"} | {
                    "metrics": {"ic": f["report"]["ic"], **{k: v for k, v in f["report"]["strategy"].items() if k not in hidden}},
                    "test_metrics": tests.get(f.get("freeze_id")),
                }
                for f in records if all(not v or f.get(k) == v for k, v in filters.items())]

    @application.get("/api/factors/{ident}")
    def factor_detail(ident: str, request: Request):
        store = request.app.state.store
        factor = store.get("factor", ident)
        if "price_semantics" not in factor:
            dataset = store.get("dataset", factor["dataset_id"])
            factor["price_semantics"] = dataset.get("price_semantics", "trade_bar")
        restore_drawdown(factor["report"])
        return factor | present_formula(Runtime(store), factor)

    @application.get("/api/factors/{ident}/financial-sample")
    def financial_sample(ident: str, phase: str, symbol: str, day: str, request: Request):
        from .fundamental_report import sample
        store = request.app.state.store
        return sample(store, store.get("factor", ident), phase, symbol, day)

    @application.get("/api/factors/{ident}/correlations")
    def factor_correlations(ident: str, request: Request):
        return FactorLibrary(request.app.state.store).correlation_matrix(ident)

    @application.post("/api/factors/{ident}/group-report")
    def submit_group_report(ident: str, request: Request, holdout_id: str | None = None):
        store = request.app.state.store
        key, factor, _ = group_report_input(store, ident, holdout_id)
        if store.find("group_report", key):
            return {"status": "completed", "result": {"report_id": key}}
        task = store.find("task", factor["task_id"]) or {}
        jobs = request.app.state.data_jobs
        memory = min(task.get("memory_mb", 2048), jobs.pool.limit_mb)
        return jobs.submit("group_report", {"factor_id": ident, "holdout_id": holdout_id},
                           {"memory_mb": memory, "seconds": task.get("time_budget", 300)})

    @application.get("/api/factors/{ident}/group-report")
    def get_group_report(ident: str, request: Request, holdout_id: str | None = None):
        store = request.app.state.store
        key, _, _ = group_report_input(store, ident, holdout_id)
        cached = store.find("group_report", key)
        if cached:
            return cached
        key, _, _ = group_report_input(store, ident, holdout_id, version=1)
        return store.get("group_report", key)

    @application.get("/api/factors/{ident}/group-report-job")
    def get_group_report_job(ident: str, request: Request, holdout_id: str | None = None):
        store = request.app.state.store
        group_report_input(store, ident, holdout_id)
        return next((job for job in store.list("data_job") if job["operation"] == "group_report" and
                     job["params"].get("factor_id") == ident and job["params"].get("holdout_id") == holdout_id), None)

    @application.get("/api/factors/{ident}/portfolio-comparison")
    @application.post("/api/factors/{ident}/portfolio-comparison")
    def portfolio_comparison(ident: str, request: Request, holdout_id: str | None = None):
        store = request.app.state.store
        key, factor, _ = group_report_input(store, ident, holdout_id)
        cached = store.find("portfolio_comparison", key)
        if cached:
            return {"report": cached, "job": None}
        params = {"factor_id": ident, "holdout_id": holdout_id}
        if request.method == "GET":
            job = next((job for job in store.list("data_job") if job["operation"] == "portfolio_comparison"
                        and job["params"] == params), None)
        else:
            task = store.find("task", factor["task_id"]) or {}
            jobs = request.app.state.data_jobs
            memory = min(task.get("memory_mb", 2048), jobs.pool.limit_mb)
            job = jobs.submit("portfolio_comparison", params,
                              {"memory_mb": memory, "seconds": task.get("time_budget", 300)})
        return {"report": None, "job": job}

    @application.post("/api/factors/{ident}/attribution")
    def attribution(ident: str, payload: dict, request: Request):
        store = request.app.state.store
        for dataset_id in payload.get("risk_dataset_ids", []):
            source = store.get("dataset", dataset_id)
            model = source.get("risk_model")
            if source["data_type"] not in {"risk_exposure", "risk_returns"} or not isinstance(model, dict):
                raise ValueError("风险数据需要登记模型标识及版本")
            if not model.get("id") or not model.get("version") or any(
                model[key] != payload.get("model", {}).get(key) for key in ("id", "version")
            ):
                raise ValueError("风险数据的模型或版本与请求不一致")
        def frame(value):
            result = pd.DataFrame.from_dict(value, orient="index")
            result.index = pd.to_datetime(result.index, utc=True)
            return result.sort_index()
        weights = frame(payload["weights"])
        exposures = {key: frame(value) for key, value in payload["exposures"].items()}
        realized = pd.Series(payload["realized_returns"], dtype=float)
        realized.index = pd.to_datetime(realized.index, utc=True)
        result = barra_attribution(weights, exposures, frame(payload["factor_returns"]), realized, payload["model"])
        factor = store.get("factor", ident)
        factor["report"]["attribution"] = result
        store.put("factor", factor)
        return result

    @application.post("/api/factors/{ident}/holdout")
    def holdout(ident: str, request: Request, purpose: str | None = None):
        store = request.app.state.store
        factor = store.get("factor", ident)
        jobs = request.app.state.data_jobs
        if purpose not in {None, "backfill", "report_only"}:
            raise ValueError("报告用途无效")
        if factor.get("freeze_id"):
            frozen = store.get("frozen_research", factor["freeze_id"])
            return enqueue_frozen_test(store, factor, frozen, purpose=purpose,
                                       limit_mb=jobs.pool.limit_mb, enqueue=True)
        if purpose is not None:
            raise ValueError("此报告用途需要已冻结的研究配置")
        job = jobs.submit("holdout", {"factor_id": ident})
        report = jobs.wait(job["id"])
        return store.get("holdout_report", report["report_id"])

    @application.get("/api/factors/{ident}/holdout")
    def holdout_status(ident: str, request: Request, purpose: str | None = None):
        if purpose not in {None, "backfill", "report_only"}:
            raise ValueError("报告用途无效")
        store = request.app.state.store
        factor = store.get("factor", ident)
        if factor.get("freeze_id"):
            frozen = store.get("frozen_research", factor["freeze_id"])
            state = enqueue_frozen_test(store, factor, frozen, purpose=purpose)
            if state and "report" in state:
                latest = store.get("factor", ident)
                return {"report": state["report"], "job": None, "decision": latest.get("decision")}
            return {"report": None, "job": state}
        return {"report": None,
                "job": next((job for job in store.list("data_job") if job["operation"] == "holdout" and
                             job["params"].get("factor_id") == ident), None)}

    build = Path(__file__).resolve().parents[1] / "frontend" / "dist"
    if build.exists():
        application.mount("/assets", StaticFiles(directory=build / "assets"), name="assets")
        @application.get("/")
        def index():
            return FileResponse(build / "index.html")
    return application


app = create_app()
