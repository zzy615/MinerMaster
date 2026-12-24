"""Persistent local data work, isolated from the HTTP process."""
import os
import shutil
import subprocess
import sys
import threading
import time

import psutil

from .resources import Budget, BudgetExceeded, MIB, Meter, process_tree_rss, stop_process_tree, windows_memory_limit
from .store import dataset_inputs


TERMINAL = {"completed", "cancelled", "failed", "interrupted"}
IMPORT_OPERATIONS = {"publish", "publish_folder"}
LOCAL_READ_OPERATIONS = IMPORT_OPERATIONS | {"preview", "financial_preview", "industry_preview"}
IMPUTATION_OPERATION = "financial_imputation"


def enqueue_frozen_test(store, factor, frozen, *, purpose=None, limit_mb=None, enqueue=False):
    from .config import Settings
    from .research_input import RESEARCH_SCAN_BYTES
    task = frozen["task"]
    ceiling = limit_mb if limit_mb is not None else Settings.load().worker_memory_limit_mb
    params = {"factor_id": factor["id"], "independent": True}
    if purpose:
        params["purpose"] = purpose
    kind = "admission_backfill" if purpose == "backfill" else "holdout_report"
    ident = frozen["id"] + ":holdout" if purpose == "report_only" else frozen["id"]
    with store.connect(immediate=True) as db:
        saved = store.find(kind, ident, db)
        values_ready = not saved or not saved.get("evidence") or store.path(saved["evidence"]["values_path"]).is_file()
        if saved and values_ready and (purpose or factor.get("admission_mode") != "test" or
                                       store.get("factor", factor["id"], db).get("decision")):
            return {"status": "completed", "report": saved}
        current = next((job for job in store.list("data_job", db)
                        if job["operation"] == "holdout" and job["params"] == params), None)
        if current and (current["status"] not in TERMINAL or not enqueue):
            return current
        if not enqueue:
            return None
        budget = Budget(memory_mb=min(task.get("memory_mb", 2048), ceiling),
                        seconds=task.get("time_budget", 300), scan_bytes=RESEARCH_SCAN_BYTES)
        return store.put("data_job", {"status": "queued", "operation": "holdout",
                                     "params": params, "budget": budget.effective()}, db)


def operation_budget(operation, limits):
    limits = dict(limits or {})
    if operation == IMPUTATION_OPERATION:
        return Budget(**{**limits, "seconds": None, "scan_bytes": None, "output_bytes": None})
    if operation in IMPORT_OPERATIONS or operation in {"financial_preview", "industry_preview"}:
        limits["seconds"] = None
    elif limits.get("seconds", 300) is None:
        raise ValueError("此作业需要有效的时间预算")
    if operation in LOCAL_READ_OPERATIONS:
        return Budget.for_local_read(**limits)
    if limits.get("memory_mb", 512) is None:
        raise ValueError("此类数据作业必须设置内存预算")
    if any(key in limits and limits[key] is None for key in ("scan_bytes", "output_bytes")):
        raise ValueError("此类数据作业必须设置读写预算")
    return Budget(**limits)


class DataJobs:
    def __init__(self, store, pool):
        self.store, self.pool = store, pool
        self.stop = threading.Event()
        for job in store.list("data_job"):
            if job["status"] in {"running", "cancelling"}:
                store.put("data_job", {**job, "status": "interrupted", "error": "上次服务退出"})
        self.thread = threading.Thread(target=self.monitor, daemon=True)
        self.thread.start()

    def submit(self, operation, params, budget=None):
        if operation not in {"preview", "financial_preview", "industry_preview", "publish", "publish_folder", "input_plan", "derive", "rebind", "holdout",
                             "group_report", "portfolio_comparison", "ic_decay"}:
            raise ValueError("未知数据作业类型")
        limits = dict(budget or {})
        if operation in {"input_plan", "group_report", "portfolio_comparison", "ic_decay"}:
            from .research_input import RESEARCH_SCAN_BYTES
            limits.setdefault("scan_bytes", RESEARCH_SCAN_BYTES)
            limits.setdefault("seconds", params.get("time_budget", 300))
        budget = operation_budget(operation, limits)
        if budget.memory_mb is not None and budget.memory_mb > self.pool.limit_mb:
            raise BudgetExceeded("数据作业内存请求超过本机共享额度")
        with self.store.connect(immediate=True) as db:
            if operation in {"input_plan", "derive", "rebind"}:
                for ident in dataset_inputs(params):
                    self.store.get("dataset", ident, db)
            if (operation == "holdout" and params.get("independent")) or operation in {"portfolio_comparison", "ic_decay"}:
                self.store.get("factor", params["factor_id"], db)
                existing = next((job for job in self.store.list("data_job", db)
                                 if job["operation"] == operation and job["params"] == params
                                 and job["status"] not in TERMINAL), None)
                if existing:
                    return existing
            return self.store.put("data_job", dict(status="queued", operation=operation,
                                                  params=params, budget=budget.effective()), db)

    def cancel(self, ident):
        with self.store.connect(immediate=True) as db:
            job = self.store.get("data_job", ident, db)
            if job["status"] in {"queued", "running"}:
                job["status"] = "cancelled" if job["status"] == "queued" else "cancelling"
                self.store.put("data_job", job, db)
            return job

    def wait(self, ident, seconds=30):
        end = time.monotonic() + seconds
        while True:
            job = self.store.get("data_job", ident)
            if job["status"] == "completed":
                return job["result"]
            if job["status"] in TERMINAL:
                raise ValueError(job.get("error") or job["status"])
            if time.monotonic() >= end:
                break
            time.sleep(.1)
        if job["operation"] not in IMPORT_OPERATIONS:
            self.cancel(ident)
        raise ValueError("等待本地数据作业超时，请使用后台作业入口")

    def retry(self, ident):
        with self.store.connect(immediate=True) as db:
            job = self.store.get("data_job", ident, db)
            if job["status"] not in {"failed", "interrupted"}:
                raise ValueError("仅可重试失败或中断的作业")
            if job["operation"] in {"input_plan", "derive", "rebind", IMPUTATION_OPERATION}:
                for dataset_id in dataset_inputs(job["params"]):
                    self.store.get("dataset", dataset_id, db)
            if len(ident) != 32 or any(value not in "0123456789abcdef" for value in ident):
                raise ValueError("作业标识无效")
            stage = self.store.root / "staging" / ident
            if stage.resolve() != stage:
                raise ValueError("拒绝清理经过链接的暂存目录")
            if stage.is_dir():
                shutil.rmtree(stage)
            reset = {**job, "status": "queued", "error": None, "progress": None,
                     "budget": operation_budget(job["operation"], job["budget"]).effective()}
            return self.store.put("data_job", reset, db)

    def monitor(self):
        while not self.stop.wait(.1):
            for job in reversed(self.store.list("data_job")):
                if self.stop.is_set():
                    return
                if job["status"] != "queued":
                    continue
                try:
                    budget = operation_budget(job["operation"], job["budget"])
                    independent = (job["operation"] == IMPUTATION_OPERATION or
                                   job["operation"] == "holdout" and job["params"].get("independent") or
                                   job["operation"] in {"group_report", "portfolio_comparison", "ic_decay"} and
                                   job["params"].get("holdout_id"))
                    if independent:
                        requested = self.pool.limit_mb if job["operation"] == IMPUTATION_OPERATION else budget.memory_mb
                        memory = self.pool.allocate(job["id"], "data", requested, fixed=False)
                        ready = memory is not None
                        if ready:
                            job["budget"] = {**job["budget"], "memory_mb": memory}
                    else:
                        ready = self.pool.acquire(job["id"], "data", budget.memory_mb)
                except ValueError as exc:
                    self.finish(job["id"], "failed", str(exc))
                    continue
                if ready:
                    try:
                        self.execute(job)
                    except Exception as exc:
                        self.finish(job["id"], "failed", str(exc))
                    finally:
                        self.pool.release(job["id"])
                    break

    def finish(self, ident, status, error, *, running_only=False):
        with self.store.connect(immediate=True) as db:
            latest = self.store.get("data_job", ident, db)
            if latest["status"] not in TERMINAL and (not running_only or latest["status"] in {"running", "cancelling"}):
                self.store.put("data_job", {**latest, "status": status, "error": error}, db)

    def execute(self, job):
        ident = job["id"]
        budget = operation_budget(job["operation"], job["budget"])
        with self.store.connect(immediate=True) as db:
            latest = self.store.get("data_job", ident, db)
            if latest["status"] != "queued":
                return
            self.store.put("data_job", {**latest, "status": "running", "budget": budget.effective()}, db)
        env = dict(os.environ)
        for key in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS", "ARROW_NUM_THREADS"):
            env[key] = "1"
        start = time.monotonic()
        with subprocess.Popen([sys.executable, "-m", "minermaster.data_jobs", str(self.store.root), ident],
                              env=env, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as process:
            peak = 0
            stopping_since = None
            while process.poll() is None:
                latest = self.store.get("data_job", ident)
                if latest["status"] == "cancelling":
                    stopping_since = stopping_since or time.monotonic()
                try:
                    peak = max(peak, process_tree_rss(process.pid))
                except psutil.NoSuchProcess:
                    pass
                reason = None
                if self.stop.is_set():
                    reason = ("interrupted", "服务退出")
                elif stopping_since and time.monotonic() - stopping_since > 3:
                    reason = ("cancelled", "取消等待超时，工作进程已停止")
                elif budget.memory_mb is not None and peak > budget.memory_mb * MIB:
                    reason = ("failed", "工作进程超过内存预算")
                elif budget.seconds is not None and time.monotonic() - start > budget.seconds:
                    reason = ("failed", "工作进程达到时间预算")
                if reason:
                    stop_process_tree(process.pid)
                    process.wait()
                    self.finish(ident, *reason, running_only=True)
                    break
                self.stop.wait(.05)
            self.finish(ident, "cancelled" if stopping_since else "failed",
                        f"工作进程退出，未返回作业结果: {process.returncode}", running_only=True)
            with self.store.connect(immediate=True) as db:
                latest = self.store.get("data_job", ident, db)
                latest["sampled_peak_rss"] = peak
                self.store.put("data_job", latest, db)

    def close(self):
        self.stop.set()
        self.thread.join(timeout=5)


def work(root, ident):
    from .store import Workspace
    store = Workspace(root)
    job = store.get("data_job", ident)
    budget = operation_budget(job["operation"], job["budget"])

    def update(**values):
        with store.connect(immediate=True) as db:
            latest = store.get("data_job", ident, db)
            if latest["status"] not in TERMINAL:
                store.put("data_job", {**latest, **values}, db)

    checked = 0.0
    cancelled_state = False

    def cancelled():
        nonlocal checked, cancelled_state
        now = time.monotonic()
        if now - checked >= .1:
            checked = now
            cancelled_state = store.get("data_job", ident)["status"] in {"cancelling", "cancelled"}
        return cancelled_state

    meter = Meter(budget, cancelled)
    try:
        limit_handle = windows_memory_limit(budget.memory_mb)
        meter.check()
        from .ingestion import preview, publish
        params = job["params"]
        if job["operation"] == "preview":
            result = preview(params["path"], meter=meter)
        elif job["operation"] == "financial_preview":
            from .financial import financial_preview
            result = financial_preview(params["path"], meter, progress=lambda value: update(progress=value))
        elif job["operation"] == "industry_preview":
            from .industry import preview_directory
            result = preview_directory(params["path"], params["security_master"], meter)
        elif job["operation"] == "publish":
            result = publish(store, **params, budget=budget, meter=meter, publication_id=ident,
                             progress=lambda value: update(progress=value))
            result = {"dataset_id": result["id"], "path": result["path"]}
        elif job["operation"] == "publish_folder":
            from .folder_import import publish_folder
            result = publish_folder(store, **params, budget=budget, meter=meter, publication_id=ident,
                                    progress=lambda value: update(progress=value))
            result = {"dataset_id": result["id"], "path": result["path"], **result.get("folder_import", {})}
        elif job["operation"] == "input_plan":
            from .research_input import prepare
            result, _ = prepare(store, params, meter=meter, materialize=False,
                                progress=lambda value: update(progress=value))
        elif job["operation"] == IMPUTATION_OPERATION:
            from .financial_import import run_job
            result = run_job(store, ident, params, meter,
                             lambda value: update(progress={**meter.report(), **value}))
        elif job["operation"] == "derive":
            from .events import derive_bars, derive_book_features, join_financials
            dataset = store.get("dataset", params["dataset_id"])
            scope = {key: params[key] for key in ("start", "end", "symbols") if key in params}
            if dataset.get("manifest_schema_version") == 2 and dataset.get("scope_required", True) and not (scope.get("start") and scope.get("end")):
                raise ValueError("请明确指定派生起止时间")
            if dataset["data_type"] == "financials":
                result = join_financials(store, dataset["id"], params["price_dataset_id"], meter=meter, **scope)
            elif dataset["data_type"] in {"orderbook", "trades"}:
                converter = derive_bars if dataset["data_type"] == "trades" else derive_book_features
                result = converter(store, dataset["id"], params.get("frequency", "1min"), meter=meter, **scope)
            else:
                raise ValueError("该数据类型无需事件或财务转换")
        elif job["operation"] == "rebind":
            from .ingestion import rebind_source
            result = rebind_source(store, meter=meter, **params)
        elif job["operation"] == "holdout":
            from .holdout import holdout_report
            result = {"report_id": holdout_report(store, params["factor_id"], meter,
                                                   purpose=params.get("purpose"))["id"]}
        elif job["operation"] == "ic_decay":
            from .research_run import backfill_decay
            result = {"report_id": backfill_decay(store, params["factor_id"], meter)}
        elif job["operation"] == "group_report":
            from .group_reports import compute_group_report
            result = {"report_id": compute_group_report(store, params["factor_id"], params.get("holdout_id"), meter)["id"]}
        elif job["operation"] == "portfolio_comparison":
            from .group_reports import compute_portfolio_comparison
            result = {"report_id": compute_portfolio_comparison(store, params["factor_id"],
                                                                 params.get("holdout_id"), meter)["id"]}
        else:
            raise ValueError("作业类型尚不支持")
        update(status="completed", result=result, progress=meter.report())
    except InterruptedError as exc:
        progress = store.get("data_job", ident).get("progress") or {}
        update(status="cancelled", error=str(exc), progress={**progress, **meter.report()})
    except Exception as exc:
        progress = store.get("data_job", ident).get("progress") or {}
        update(status="failed", error=str(exc), progress={**progress, **meter.report()})


if __name__ == "__main__":
    work(*sys.argv[1:])
