import pytest

from minermaster.patterns import review, recall, similarity, complexity
from minermaster.research import prepare_operators
from minermaster.store import Workspace


def test_structures():
    a = "cs_rank(ts_mean(close,5))"
    assert similarity(a,"-cs_rank(ts_mean(close,20))")==1
    assert similarity("mul(close,volume)","volume*close")==1
    assert similarity("sub(close,volume)","volume-close")<.85
    assert similarity(a,"cs_rank(ts_mean(volume,5))")<.85
    assert review("cs_rank(cs_rank(ts_mean(close,10)))",[],[a])["reason"]
    assert review("cs_rank(ts_delta(volume,10))",[],[a])["reason"] is None
    with pytest.raises(ValueError):
        complexity("ts_mean(close,4)+1+2+3+4")
    with pytest.raises(ValueError):
        complexity("abs(abs(abs(abs(abs(abs(cs_rank(close)))))))")


def test_recall_merges_only_training_evidence(tmp_path):
    store = Workspace(tmp_path)
    scope = dict(lineage=["prices"],start="2020-01-01",end="2023-01-01")
    dataset = dict(id="x",version="a")
    def save(expr, **kw):
        data = dict(**scope, expression=expr, dataset_id="x", dataset_version="a",
                    purpose="training", mode="cross_sectional",pattern="failure")
        store.put("memory",{**data,**kw})
    expr = "cs_rank(ts_mean(close,5))"
    save(expr, purpose="admission_test")
    save(expr, end="2024-01-01")
    save(expr, dataset_version="b")
    save(expr, lineage=["unrelated"])
    def read():
        return recall(store,scope,dataset,"cross_sectional","动量")
    assert not read()
    save(expr)
    save(expr.replace("5","20"))
    assert read()[0]["outcomes"]=={"failure":2}
    assert review(expr,read(),[])["reason"]
    assert not review("cs_rank(ts_delta(volume,5))",read(),[])["reason"]


def test_transition_parameter_regularization(tmp_path):
    candidates = [dict(name=f"turn{i}", kernel="rolling_transition_rate",
                       rule={"event":"up","after":"down","lag":i}) for i in [1,2]]
    passed, rejected, _ = prepare_operators(Workspace(tmp_path),"round",candidates,{})
    assert list(passed)==["turn1"] and "lag" in rejected[0]["reason"]

