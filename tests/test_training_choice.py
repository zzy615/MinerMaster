from dataclasses import replace
import pandas as pd
import pytest
from minermaster.training_choice import curves, prepare, decide, Unresolved
from minermaster.research_protocol import ResearchProtocol
from minermaster.evaluation import EvaluationConfig
from minermaster.resources import Budget, Meter

cfg=EvaluationConfig(train_end='2024-01-01',test_start='2024-02-01',test_end='2024-03-01')
policy=ResearchProtocol(version=5,selection_version=1,horizons=[6,8])

def blocks(signs):
    return [{h:pd.DataFrame(dict(common=[s/h]*5,holding=[s/h]*5,marginal=[s/h]*5))
             for h in policy.horizons} for s in signs]

@pytest.mark.parametrize('schedule,interval',[('whole',7),('staggered',1)])
def test_seven(schedule,interval):
    ev=prepare(blocks([-1,-1,-1,1]),policy,cfg,1)
    returns={h:{k:([.02 if h==7 else .01,-.001],.1) for k in [1,2,3]} for h in policy.horizons}
    c=decide(ev,policy,replace(cfg,schedule=schedule),returns)
    assert ev['conflict'] and c.direction==-1 and c.horizon==c.holding_period==7
    assert c.rebalance_interval==interval
    assert ev['ranking'][0]['h']==7

def test_reject_and_lock():
    with pytest.raises(Unresolved):
        prepare(blocks([-1,-1,1,.5]),policy,cfg,1)
    ev=prepare(blocks([1]*4),policy,cfg,None)
    with pytest.raises(Unresolved):
        decide(ev,policy,cfg,{7:{1:([.01,.01],0),2:([.01,.01],0)}})
    lock=replace(policy,fixed_horizon=8,fixed_direction=-1)
    ev=prepare(blocks([1]*4),lock,cfg,None)
    assert decide(ev,lock,cfg,{}).direction==-1 and ev['override'] and ev['h']==8
    ev=prepare(blocks([1]*4),policy,cfg,None)
    assert decide(ev,policy,cfg,{},'单位未知').horizon==6 and not ev['ranking']

def test_forward_ties_and_no_future_blocks():
    ev=prepare(blocks([1,1,1,-.1]),policy,cfg,None)
    baseline=prepare(blocks([1,1,1,1]),policy,cfg,None)
    assert ev['folds']==baseline['folds']
    same={h:{k:([.01,-.001],.2 if h==6 else .1) for k in (1,2,3)} for h in policy.horizons}
    assert decide(ev,policy,cfg,same).horizon==7
    with pytest.raises(Unresolved):
        decide(baseline,policy,cfg,{6:{1:same[6][1],2:same[6][2]},7:{2:same[7][2],3:same[7][3]}})


def test_unknown_units_do_not_start_ledger(monkeypatch):
    from minermaster import l1_signals
    monkeypatch.setattr(l1_signals,'stream',lambda *args: pytest.fail('unexpected reread'))
    dates=pd.date_range('2024-01-01',periods=16)
    daily={day:[{h:(1/h,1/h,.1) for h in policy.horizons}] for day in dates}
    ev=l1_signals.minute_selection(None,{'l1':{'unit':'unknown'}},cfg,None,None,[],policy,daily,[None])[0]
    assert ev['h']==6 and ev['source']=='仅预测诊断' and not ev['ranking']


def test_delay_break_and_boundary():
    from minermaster.l1_signals import grid
    ix=grid(pd.Timestamp('2025-01-02',tz='Asia/Shanghai'),'end')[118:123]
    x=pd.DataFrame([[1,2,3,4]]*5,index=ix)
    p=x*0+10
    p.iloc[2]=[11,12,13,14]
    p.iloc[3]=[14,13,12,11]
    r=curves(x,p,[1,2],cfg,Meter(Budget(memory_mb=1024)))
    assert r[1].holding.iloc[0]==pytest.approx(1)
    assert r[2].holding.iloc[0]==pytest.approx(-1)
    assert r[2].marginal.iloc[0]<-.99
    assert r[2].holding.iloc[-3:].isna().all()

def test_daily_freeze(tmp_path,monkeypatch):
    from minermaster.demo import create_demo
    from minermaster.store import Workspace
    from minermaster.tasks import run_job
    from minermaster.research_run import independent_report
    store=Workspace(tmp_path)
    demo=create_demo(store,periods=500)
    from minermaster import tasks, research_run
    reads=[]
    prepare=tasks.prepare
    def track(*args,**kwargs):
        reads.append(kwargs.get('phase','training'))
        return prepare(*args,**kwargs)
    for module in (tasks,research_run):
        monkeypatch.setattr(module,'prepare',track)
    monkeypatch.setattr('minermaster.tasks.random_search',lambda *_:iter(['close']))
    job=store.put('task',dict(dataset_id=demo['dataset']['id'],engine='random',fields=['close'],
        evaluation=dict(demo['evaluation'],commission_bps=5,slippage_bps=3),
        research=dict(version=5,selection_version=1,horizons=[1,20],tune_parameters=True),
        input_start='2024-01-01',max_candidates=1,status='queued'))
    run_job(str(store.root),job['id'])
    task=store.get('task',job['id'])
    assert task['status']=='completed',task.get('error')
    assert task['result_ids'],[n.get('validation_error') for n in store.list('node')]
    ident=task['result_ids'][0]
    frozen=store.get('frozen_research',ident)
    ev=frozen['training_choice']
    assert len(ev['points'])==20 and ev['h']==ev['ranking'][0]['h']
    print('daily',ev['h'],ev['direction'],ev['ranking'])
    before=[store.list(k) for k in ('node','memory','factor')]
    replay=research_run.replay_frozen
    def reverse(*args,**kwargs):
        plan,v,p,e,c=replay(*args,**kwargs)
        return plan,v,1/p,e,c
    monkeypatch.setattr(research_run,'replay_frozen',reverse)
    result=independent_report(store,ident,Meter(Budget(memory_mb=2048)))['report']
    assert reads==['training','test']
    assert result['adjusted_ic']==result['ic']*ev['direction']
    assert store.get('frozen_research',ident)==frozen
    assert before[:2]==[store.list(k) for k in ('node','memory')]
    assert store.get('factor',ident)['training_choice']==ev
