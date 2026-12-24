"""Opt-in paid single round, isolated full-market daily audit."""
import os
import sys
for k in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS"):
    os.environ[k] = "1"

import gc
import json
import sqlite3
import time
import threading
from pathlib import Path
from contextlib import contextmanager
import psutil
import pandas as pd

from scripts.live_l1_audit import isolated, sample
from minermaster import tasks, screening, research_run, research_input
from minermaster.store import Workspace
from minermaster.resources import Budget, Meter, ResourcePool, windows_memory_limit, commit_available, MIB

diagnostic = "--training-diagnostic" in sys.argv
out = {"stages": [], "tests": []}
inputs_only = "--inputs-only" in sys.argv
path = Path("reports/l1_daily_input_full.json" if inputs_only else "reports/l1_all_fields_deepseek.json")
if diagnostic:
    path = Path("reports/l1_training_diagnostic.json")
proc = psutil.Process()
stack = []
done = threading.Event()


def save():
    path.write_text(json.dumps(out, ensure_ascii=False, default=str, indent=2), encoding="utf8")


def sample_memory():
    mem = proc.memory_info()
    free = commit_available()
    for row in stack.copy():
        row["rss"] = max(row["rss"], mem.rss)
        row["private"] = max(row["private"], getattr(mem, "private", 0))
    if free is not None:
        out["min_commit_free"] = min(out.get("min_commit_free", free), free)
    if max(mem.rss, getattr(mem, "private", 0)) >= 8192*MIB or free is not None and free <= 256*MIB:
        out["status"] = "memory_stopped"
        save()
        os._exit(2)


def monitor():
    while not done.wait(.05):
        sample_memory()


@contextmanager
def stage(name):
    row = dict(name=name, rss=0, private=0)
    stack.append(row)
    out["stages"].append(row)
    start = time.perf_counter()
    try:
        sample_memory()
        yield
    finally:
        sample_memory()
        row["seconds"] = round(time.perf_counter()-start, 3)
        stack.pop()
        print(row, flush=True)
        save()


def trace(module, name):
    original = getattr(module, name)
    def call(*args, **kwargs):
        with stage(name):
            return original(*args, **kwargs)
    setattr(module, name, call)


def summary(r):
    return {k:v for k,v in {**r, **r["strategy"]}.items() if isinstance(v,(int,float,str)) or v is None}


def run():
    windows_memory_limit(8192)
    for module, key in ((tasks,"prepare"), (tasks,"research_panels"), (tasks.DeepSeek,"propose"),
                        (screening,"sample"), (tasks,"validate_candidates"), (research_run,"evaluate"),
                        (research_run,"stage_panels")):
        trace(module,key)
    with isolated() as (root, _):
        store = Workspace(root)
        record, job = sample("daily")
        with sqlite3.connect("file:workspace/catalog.sqlite?mode=ro", uri=True) as db:
            record = json.loads(db.execute("select body from records where kind='dataset' and id=?", (record["id"],)).fetchone()[0])
        files = record["source_files"]
        assert len(files) == 428
        dates = [pd.Timestamp(Path(x["path"]).stem[5:]) for x in files]
        assert dates == sorted(dates)
        split = int(.9 * len(dates))
        job.pop("symbols", None)
        job.update(all_symbols=True, memory_mb=8192, time_budget=2400, input_start=str(dates[0].date()), warmup_bars=10)
        job["fields"] = [f["mapped_to"] for f in record["fields"] if f["dtype"].lower().startswith(("int","uint","float","bool"))]
        if diagnostic:
            job["l1"] = dict(mode="daily")
            job["l1"]["rules"] = {k:"mean" for k in job["fields"] if k.startswith(("bid_", "ask_")) or k in ("spread_1","book_imbalance_1","stale","long_stale","mid_px","vwap_1m")}
        job["idea"] = "研究五档深度不对称和流动性冲击后的短期反转，结合成交额、报价陈旧占比与买卖价差，窗口不超过5分钟。"
        job["l1"]["parallelism"] = "fast"
        job["evaluation"].update(train_end=str(dates[split-1].date())+"T08:00Z",
                                 test_start=str(dates[split].date()), test_end=str(dates[-1].date())+"T08:00Z")
        out.update(files=len(files), evaluation=job["evaluation"], fields=job["fields"], start=job["input_start"])
        store.put("dataset",record)
        if diagnostic:
            from minermaster.research_protocol import selection_config, research_config
            from minermaster.formula import Runtime
            from dataclasses import replace
            prior = json.loads(Path("reports/l1_all_fields_deepseek.json").read_text(encoding="utf8"))
            expressions = [n["expression"] for n in prior["nodes"] if n.get("screen_error")]
            rt = Runtime()
            defs = [rt.parse(e, job["fields"]) for e in expressions]
            job["fields"] = sorted({"last_px"}.union(*(set(d.fields) for d in defs)))
            job["l1"]["rules"] = {k:v for k,v in job["l1"]["rules"].items() if k in job["fields"]}
            out.update(fields=job["fields"], diagnostic=[], purpose="training_only")
            meter = Meter(Budget(memory_mb=8192,seconds=None,scan_bytes=None))
            plan, fields = research_run.stage_panels(store,job,"training",meter)
            out["input"] = plan["read_metrics"]
            cfg = replace(selection_config(research_config(job)[0],job),direction=-1)
            prices = fields["last_px"]
            for d in defs:
                with stage(d.expression):
                    signal = research_run.formula_values(rt,d,fields,prices,meter)
                    r = research_run.evaluate(signal,prices,cfg,fields["_execution_quotes"],aligned=True,purpose="training",meter=meter)
                    out["diagnostic"].append(dict(expression=d.expression,direction=-1,metrics=summary(r)))
            out["status"] = "training_diagnostic_only"
            return
        if inputs_only:
            job["evaluation"]["train_end"] = str(dates[-1].date())+"T08:00Z"
            job["evaluation"]["test_start"] = str((dates[-1]+pd.Timedelta(days=1)).date())
            job["evaluation"]["test_end"] = str((dates[-1]+pd.Timedelta(days=10)).date())
        with stage("preflight"):
            plan,_ = research_input.prepare(store,job,materialize=False)
            out["plan"] = {k:plan[k] for k in ("read_metrics","timestamps","rows","stock_universe")}
        if inputs_only:
            out.update(status="inputs_only", last_day=str(dates[-1].date()))
            return
        coord = tasks.Coordinator(store,resource_pool=ResourcePool(limit_mb=8192))
        coord.close()
        task = coord.submit(job)
        with stage("mining"):
            tasks.run_job(root,task["id"])
        task = store.get("task",task["id"])
        out["task"] = {k:task.get(k) for k in ("status","error","error_type","stage_seconds","llm_tokens","llm_calls")}
        out["handoff"] = task.get("input_plan",{}).get("input_cache_hit")
        out["calls"] = [{k:r.get(k) for k in ("served_model","status","error_code","phase")} for r in store.list("llm_call")]
        out["nodes"] = [{k:n.get(k) for k in ("expression","screen","screen_error","error","score","candidate_state")} for n in store.list("node")]
        out["training"] = [dict(expression=f["expression"], metrics=summary(f["report"])) for f in store.list("factor")]
        if task["status"] != "completed":
            raise RuntimeError(task.get("error"))
        gc.collect()
        for ident in task["result_ids"]:
            with stage("frozen_test"):
                result = research_run.independent_report(store,ident,Meter(Budget(memory_mb=8192,seconds=None,scan_bytes=None)))
                report = result["report"]
                out["tests"].append(dict(expression=store.get("factor",ident)["expression"], metrics=summary(report),
                    decision=store.get("factor",ident).get("decision"), rows=result["input_plan"]["rows"],
                    workers=result["input_plan"]["read_metrics"]["daily_workers"]))
        out["status"] = "completed" if out["tests"] else "no_frozen_candidates"


if __name__ == "__main__":
    start = time.perf_counter()
    threading.Thread(target=monitor, daemon=True).start()
    try:
        run()
    except Exception as exc:
        out.update(status="failed", error=str(exc))
        raise
    finally:
        done.set()
        out.update(seconds=time.perf_counter()-start, peak=getattr(proc.memory_info(),"peak_wset",None))
        save()
