"""Offline training-input benchmark, no API calls."""
import json
import sys
import time
import psutil
from scripts.live_l1_audit import sample, isolated, Workspace, prepare
from pathlib import Path
import hashlib,pandas as pd
from minermaster.research_input import research_panels
from minermaster.evaluation import EvaluationConfig
def measure(mode,store,params):
    t=time.perf_counter()
    plan,_=prepare(store,params,materialize=False)
    u=time.perf_counter()
    temp=sum(p.stat().st_size for p in store.path("cache").glob("l1-*"))
    task=dict(params,id="audit",stock_universe={k:v for k,v in plan["stock_universe"].items() if k in ("version","root","l1")})
    actual,raw=prepare(store,task)
    v=time.perf_counter()
    panels,_=research_panels(raw,params["fields"],EvaluationConfig(**params["evaluation"]),set())
    w=time.perf_counter()
    peak=psutil.Process().memory_info().peak_wset

    return dict(mode=mode,preflight=u-t,read=v-u,panel=w-v,peak_bytes=peak,
                hit=actual["input_cache_hit"],rows=actual["rows"],temp=temp,
                remaining=len(list(store.path("cache").glob("l1-*"))),
                digest=hashlib.sha256(pd.util.hash_pandas_object(raw,index=False).values.tobytes()).hexdigest())


if __name__=="__main__":
    mode,label=sys.argv[1:]
    assert label in ("before","after")
    from minermaster import ingestion, l1_input, l1_handoff
    if label == "before":
        # Run the old group-only scan and re-read on the exact same sample.
        from functools import partial
        ingestion.source_batches = partial(ingestion.source_batches, early_filter=False)
        def uncached(*args, consume, context, **options):
            yield from l1_input.batches(*args, **options)
        l1_handoff.handoff = uncached
    record,params=sample(mode)
    with isolated() as (root,_):
        store=Workspace(root)
        store.put("dataset",record)
        result=measure(mode,store,params)
        print(result)
        Path(f"reports/l1_{mode}_{label}.json").write_text(json.dumps(result,indent=2))
