"""Opt-in paid, isolated, one-round MinerMaster smoke test."""
import json
import sqlite3
import sys
import time
from pathlib import Path
import psutil
import pyarrow.parquet as pq
from scripts.test_workspace import isolated
from minermaster.store import Workspace
from minermaster.api import JobInput
from minermaster.tasks import Coordinator
from minermaster.research_input import prepare
from minermaster.config import Settings


def sample(mode):
    assert mode in ("minute","daily") and Settings.load().llm_url.rstrip("/")=="https://api.deepseek.com"
    daily = mode=="daily"
    db=sqlite3.connect("file:workspace/catalog.sqlite?mode=ro",uri=True)
    record=json.loads(db.execute("select body from records where kind='dataset' and json_extract(body,'$.adapter')='l1' limit 1").fetchone()[0])
    db.close()
    files=record["source_files"][:48 if daily else 3]
    record["source_files"]=files
    symbols=pq.read_table(files[0]["path"],columns=["instrument_id"])[0].unique().to_pylist()
    import pandas as pd
    status=Path("F:/daily_data/08_stock_status")
    st=pd.read_csv(status/"10_vendor_st_daily_by_year/2025.csv")
    trading=pd.read_csv(status/"08_vendor_daily_trading_status/2025/2025-01-02.csv")
    flagged=set(st.loc[st.tradeDate=="2025-01-02","secID"])|set(trading.loc[trading.isOpen==0,"secID"])
    if daily:
        # Require presence in the training interval without consulting test dates.
        valid=set(pq.read_table(next(x["path"] for x in files if "20250116" in x["path"]),
                                columns=["instrument_id"])[0].unique().to_pylist())
        symbols=[x for x in symbols if x in valid]
    selected=list(dict.fromkeys(["001914.XSHE", *sorted(flagged.intersection(symbols))[:32], *symbols[::9]]))[:512]
    fields=["last_px","bid_sz_1","ask_sz_1","delta_volume","spread_1","book_imbalance_1"]
    params=JobInput(dataset_id=record["id"],dataset_version=record["version"],engine="minermaster",
        idea="研究买卖一档挂单失衡与成交量变化对短期收益的影响，使用不超过5个bar的窗口，比较流动性与订单压力。",
        fields=fields,symbols=selected,input_start="2025-01-16" if daily else "2025-01-02T01:51Z",warmup_bars=10 if daily else 20,rounds=1,max_candidates=2,
        max_calls=5,time_budget=600,memory_mb=4096,research=dict(version=5,horizons=[1],tune_parameters=True),
        evaluation=dict(train_end="2025-02-28T08:00Z" if daily else "2025-01-03T08:00Z",
            test_start="2025-03-03" if daily else "2025-01-06",test_end="2025-03-21T08:00Z" if daily else "2025-01-06T08:00Z",
            horizon=1,holding_period=1,rebalance_interval=1,reference_price="last_px",execution_price="last_px"),
        l1=dict(version=2,mode='factor_daily' if daily else 'intraday',stamp='end',minutes=237,
                windows=['all','tail'],methods=['mean'],unit='unknown')).model_dump(exclude_none=True)
    return record, params


def main(mode):
    record, params = sample(mode)
    with isolated() as (root,_):
        store=Workspace(root)
        store.put("dataset",record)
        start=time.monotonic()
        plan,_=prepare(store,params,materialize=False)
        result=dict(mode=mode,preflight=time.monotonic()-start,rows=plan["rows"],bars=plan["timestamps"],
                    warm=plan["available_warmup_bars"],universe={k:v for k,v in plan["stock_universe"].items() if isinstance(v,int)})
        print(result,flush=True)
        from minermaster.resources import ResourcePool
        coordinator=Coordinator(store,resource_pool=ResourcePool(limit_mb=Settings.load().worker_memory_limit_mb))
        try:
            start=time.monotonic()
            task=coordinator.submit(params)
            peak=0
            while True:
                task=store.get("task",task["id"])
                try:
                    peak=max(peak,sum(p.memory_info().rss for p in psutil.Process().children(recursive=True)))
                except psutil.Error:
                    pass
                if task["status"] not in ("queued","running","cancelling"):break
                if time.monotonic()-start>660:raise TimeoutError()
                time.sleep(.25)
            result.update(wall=time.monotonic()-start,worker_peak=max(peak,task.get("peak_rss",0)),
                          parent_peak=psutil.Process().memory_info().peak_wset,
                          calls=[{k:r.get(k) for k in ("served_model","status","error_code","phase")} for r in store.list("llm_call")],
                          nodes=[{k:n.get(k) for k in ("expression","status","error","screen","score","screen_error","validation_status")} for n in store.list("node")],
                          active=sum(x.get("state")=="active" for x in store.list("training_candidate")),candidates=len(store.list("training_candidate")),factors=len(store.list("factor")),
                          task={k:task.get(k) for k in ("status","completed_candidates","stage_seconds","error","llm_tokens","elapsed_seconds","termination_reason")})
            print(json.dumps(result,default=str)[:1800],flush=True)
            Path("reports/live_l1_warm_"+mode+".json").write_text(json.dumps(result,indent=2,default=str),encoding="utf8")
        finally:
            coordinator.close()


if __name__=="__main__":
    main(sys.argv[1])
