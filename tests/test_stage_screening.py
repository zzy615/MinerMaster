import numpy as np
import pandas as pd
from minermaster.screening import improve, blocks, resolve
from minermaster.library import FactorLibrary
from minermaster.store import Workspace
from test_library import candidate


def test_final_cutoffs(tmp_path, monkeypatch):
    store = Workspace(tmp_path)
    library = FactorLibrary(store)

    def admit(ic, rank=-.01):
        row = candidate(store, ic, None, winning_rate=0, sharpe=.51, calmar=.76)
        key = row["id"]
        row["report"]["screening"] = {"score": .5}
        store.put("factor",dict(row, admission_mode="test",freeze_id=key))
        report = dict(row["report"],purpose="admission_test",icir=-.11,rank_ic=rank,rank_icir=-.12)
        report["config"]["direction"] = -1
        store.put("holdout_report",dict(id=key,factor_id=key,report=report,
                                         evidence=dict(values_path=row["values_path"],pool=row["pool"])))
        return library.admit(key)["decision"]["accepted"]

    assert not admit(-.0199)
    assert not admit(-.02,0)
    assert admit(-.02)
    monkeypatch.setattr(library,"similarity",lambda *_:.6)
    assert admit(-.02)
    monkeypatch.setattr(library,"similarity",lambda *_:.60001)
    assert not admit(-.03)


def test_block_purge_and_increment(tmp_path, monkeypatch):
    rng = np.random.default_rng(12)
    y = pd.DataFrame(rng.normal(size=(80,30)))
    assert [x["n"] for x in blocks(y,y,6,4,3)] == [14]*4
    library = FactorLibrary(Workspace(tmp_path))
    old = [dict(id=str(i),direction=1,score=.5) for i in range(2)]
    new = dict(id="new",direction=1,score=.6,config={},correlations={"0":.7})
    assert resolve(library,new,old[:1],y)==[]
    new["correlations"]["0"] = .71
    assert resolve(library,new,old[:1],y)==old[:1]
    data = {r["id"]:y+rng.normal(size=y.shape) for r in old}
    data["new"] = y+.2*rng.normal(size=y.shape)
    monkeypatch.setattr(library,"_values",lambda r:data[r["id"]])
    assert improve(library,old,new,old,y,{"min_samples":3})
    data["new"] *= -1
    assert not improve(library,old,new,old,y,{"min_samples":3})



def test_nested_samples_and_coverage():
    from minermaster.evaluation import EvaluationConfig
    from minermaster.formula import Runtime
    from minermaster.screening import sample
    rng = np.random.default_rng(10)
    dates = pd.date_range("2024-01-01", periods=48, tz="UTC")
    prices = pd.DataFrame(np.exp(rng.normal(size=(48,2100))*.01), index=dates)
    cfg = EvaluationConfig(train_end=str(dates[-1]),execution_delay=0)
    runtime = Runtime()
    definition = runtime.parse("close",{"close"})
    def run(signal):
        return sample(runtime,definition,{"close":signal},prices,(),cfg,[1],
                      {"input_start":str(dates[0])},None,[],lambda:None)
    audit, error = run(prices)
    assert not error and [a["size"] for a in audit.values()]==[500,2000]
    audit,error = run(prices*np.nan)
    assert error and "2000" not in audit


def test_batch_replacement_and_history(tmp_path,monkeypatch):
    from minermaster.screening import finalize
    from minermaster.evaluation import EvaluationConfig
    store=Workspace(tmp_path)
    lib=FactorLibrary(store)
    submitted=[]
    monkeypatch.setattr("minermaster.data_jobs.enqueue_frozen_test",lambda s,f,*a,**kw:submitted.append(f["id"]))
    def add(score):
        f=candidate(store,.015,None)
        f["report"]["screening"]=dict(score=score,direction=1)
        f.update(source_node_id=store.put("node",{})["id"],pending_snapshot={"id":f["id"]})
        return store.put("factor",f)["id"]
    def run(ids):
        return finalize(lib,ids,None,dict(id="dataset",version="v1"),
                        EvaluationConfig(train_end="2024-02-01"),lambda:None)
    a,b,c=map(add,[.3,.4,.5])
    assert run([a])==[a]
    assert run([b,c])==[c]
    assert submitted==[a,c]
    assert store.get("training_candidate",a)["replaced_by"]==c
    assert store.get("training_candidate",b)["state"]=="filtered"
    assert store.get("frozen_research",a) and not store.find("frozen_research",b)
