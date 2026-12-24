"""Local read-only sample check. Run python -B -m scripts.check_l1."""
import json
import sqlite3
from pathlib import Path
import pyarrow.parquet as pq
from minermaster.store import Workspace
from minermaster.research_input import prepare, research_panels
from minermaster.evaluation import EvaluationConfig, evaluate
from scripts.test_workspace import isolated


def check():
    db = sqlite3.connect("file:workspace/catalog.sqlite?mode=ro", uri=True)
    record = json.loads(db.execute("select body from records where kind='dataset' and json_extract(body,'$.adapter')='l1' limit 1").fetchone()[0])
    db.close()
    with isolated() as (root, _):
        store = Workspace(root)
        files = record["source_files"][:32]
        record["source_files"] = files
        store.put("dataset", record)
        symbols = pq.read_table(files[0]["path"], columns=["instrument_id"])[0].unique().to_pylist()[:24]
        for mode in ["minute", "daily"]:
            daily = mode == "daily"
            config = dict(train_end="2025-01-23" if daily else "2025-01-02T08:00Z",
                          test_start="2025-01-24" if daily else "2025-01-03",
                          test_end="2025-03-01" if daily else "2025-01-06T09:00Z",
                          reference_price="last_px",execution_price="last_px", horizon=1,
                          holding_period=1,rebalance_interval=1)
            fields = ["last_px","bid_sz_1","ask_sz_1"]
            job = dict(dataset_id=record["id"],dataset_version=record["version"],engine="minermaster",
                       fields=fields,symbols=symbols,input_start="2025-01-02",warmup_bars=0,
                       l1=dict(mode=mode,rules={"bid_sz_1":"mean","ask_sz_1":"mean"} if daily else {}),
                       evaluation=config,research=dict(version=5,horizons=[1]))
            plan,_ = prepare(store,job,materialize=False)
            cfg = EvaluationConfig(**config)
            def signals(raw):
                x,price = research_panels(raw,fields,cfg,False)
                bid,ask=x["bid_sz_1"],x["ask_sz_1"]
                return [(bid-ask)/(bid+ask),price.pct_change(fill_method=None)],price
            _,train=prepare(store,job)
            original = pq.read_table(files[0]["path"], columns=["last_px","bid_sz_1","trade_time"],
                                     filters=[("instrument_id","=",symbols[0])]).to_pandas().sort_values("trade_time")
            first = train.loc[train.symbol.eq(symbols[0])].sort_values("timestamp").iloc[0]
            assert first.last_px == original.last_px.iloc[-1 if daily else 0]
            expected = original.bid_sz_1.mean() if daily else original.bid_sz_1.iloc[0]
            assert abs(first.bid_sz_1-expected)<1e-8
            factors,px=signals(train)
            scores=[f.corrwith(px.shift(-2)/px.shift(-1)-1,axis=1).mean() for f in factors]
            pick=max(range(2),key=lambda i:abs(scores[i]))
            store.put("frozen_research",dict(id=mode,task=job))
            _,raw=prepare(store,job,phase="test",freeze_id=mode)
            factors,px=signals(raw)
            result=evaluate(factors[pick],px,cfg)
            print(mode,plan["rows"],px.shape,scores,pick,result["ic"],flush=True)


if __name__ == "__main__":
    check()
