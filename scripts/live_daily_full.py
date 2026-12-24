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

out = {"stages": [], "tests": []}
path = Path("reports/daily_handoff_full.json")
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
        import shutil
        from scripts.live_l1_audit import JobInput
        with sqlite3.connect("file:workspace/catalog.sqlite?mode=ro", uri=True) as db:
            record=json.loads(db.execute("select body from records where kind='dataset' and id=?",("176743c1799c4bd28086c5f71cd85e7f",)).fetchone()[0])
        with stage("isolate"):
            shutil.copytree(Path("workspace")/record["path"],store.path(record["path"]))
        dates=sorted(set(x["path"][5:15] for x in record["shards"]))
        split=int(.8*len(dates))
        job=JobInput(dataset_id=record["id"],dataset_version=record["version"],engine="minermaster",
            idea="研究短期日内反转与换手拥挤的交互，结合开收盘价差与成交量变化，使用2至10日窗口。",
            fields=["close","openPrice","turnoverRate","turnoverVol"],input_start=dates[0],all_symbols=True,
            memory_mb=8192,time_budget=2400,warmup_bars=20,rounds=1,max_candidates=2,max_calls=5,
            research=dict(version=5,horizons=[5],tune_parameters=True),
            evaluation=dict(train_end=dates[split-1]+"T15:59Z",test_start=dates[split],test_end=dates[-1]+"T15:59Z",
                reference_price="close",execution_price="close",horizon=5,holding_period=5,rebalance_interval=5)).model_dump(exclude_none=True)
        out.update(days=len(dates),split=split,fields=job["fields"],start=dates[0],evaluation=job["evaluation"])
        store.put("dataset",record)
        with stage("preflight"):
            plan,_ = research_input.prepare(store,job,materialize=False)
            out["plan"] = {k:plan[k] for k in ("read_metrics","timestamps","rows","stock_universe")}
        coord = tasks.Coordinator(store,resource_pool=ResourcePool(limit_mb=8192))
        coord.close()
        task = coord.submit(job)
        with stage("mining"):
            tasks.run_job(root,task["id"])
        task = store.get("task",task["id"])
        out["task"] = {k:task.get(k) for k in ("status","error","error_type","stage_seconds","llm_tokens","llm_calls")}
        out["handoff"] = task.get("input_plan",{}).get("input_cache_hit")
        out["remaining_handoffs"] = len(list(store.path("cache").glob("l1-*.arrow")))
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
                    read_start=result["input_plan"]["indexed_read_start"],workers=result["input_plan"]["read_metrics"]["daily_workers"]))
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
