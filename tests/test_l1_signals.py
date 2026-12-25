from dataclasses import asdict
import numpy as np
import pandas as pd
import pytest

from minermaster import l1_signals as ls, tasks
from minermaster.evaluation import EvaluationConfig
from minermaster.resources import Meter,Budget
from minermaster.store import Workspace
from minermaster.research_run import independent_report


def test_aggregate():
    b=pd.DataFrame([9.,1.])
    x=(b-1)/(b+1)
    assert ls.aggregate(x,{},'0-2','mean')[0]==.4
    assert ls.aggregate(x,dict(delta_volume=b*0),'0-2','weighted').isna().all()
    assert ls.aggregate(pd.DataFrame(range(240)),{},'tail','mean')[0]==224.5


def test_inventory():
    cfg=EvaluationConfig(reference_price='last_px')
    x=pd.DataFrame(np.tile(np.arange(5),(240,1)),columns=list('abcde'))
    p=x*0+10.
    data=dict(last_px=p,prev_close=p,bid_px_1=p,ask_px_1=p,bid_sz_1=p*10000,ask_sz_1=p*10000)
    day=pd.Timestamp('2025-01-01')
    book=ls.Ledger(cfg,dict(unit='shares',inventory={k:100 for k in p},tilt=1))
    x.iloc[5:]=4-x.iloc[5:]
    book.day(day,x,data,5,1)
    assert book.pos['e']>=100 and book.rejects
    book.day(day,x,{**data,'prev_close':p+1},5,1)
    assert '昨收' in book.error
    book=ls.Ledger(cfg,{})
    book.day(day,x,data,5,1)
    assert book.error


@pytest.mark.parametrize('mode',['factor_daily','intraday'])
@pytest.mark.parametrize('policy',[0,1])
def test_flow(tmp_path,monkeypatch,mode,policy):
    store=Workspace(tmp_path)
    days=pd.bdate_range('2025-01-02',periods=72,tz='Asia/Shanghai')
    cols=['last_px','bid_sz_1','ask_sz_1','bid_px_1','ask_px_1','prev_close']
    rec=store.put('dataset',dict(adapter='l1',data_type='orderbook',book_kind='snapshot',
        timezone='Asia/Shanghai',frequency='1min',asset_class='equity',market='cn',version='v',
        fields=[dict(name=k,mapped_to=k,dtype='float64') for k in cols]))
    reads=[]
    def batches(store,rec,meter,columns,lo,hi,symbols,**kwargs):
        reads.append(str(lo))
        for i,day in enumerate(days):
            if not lo<=day+pd.Timedelta(hours=10)<=hi:
                continue
            ix=ls.grid(day,'end')
            tick=np.repeat(np.arange(240),10)
            stock=np.tile(np.arange(10),240)
            price=10+stock*(i+tick/240)*.002
            if policy:
                price=price+stock*(i%3)*.001*np.sin(tick*np.pi/239)
            yield pd.DataFrame(dict(timestamp=ix.repeat(10),symbol=np.tile(list('abcdefghij'),240),
                last_px=price,bid_sz_1=stock+10000,ask_sz_1=20000,bid_px_1=price-.01,
                ask_px_1=price+.01,prev_close=10+stock*(i-1+239/240)*.002))
    monkeypatch.setattr(ls,'batches',batches)
    monkeypatch.setattr(ls,'universe_version',lambda *_:None)
    monkeypatch.setattr(tasks,'universe_version',lambda *_:None)
    cfg=EvaluationConfig(reference_price='last_px',execution_price='last_px',train_end=str(days[39].date())+'T23:59Z',
        test_start=str(days[40].date()),test_end=str(days[-1].date())+'T23:59Z',cost_mode='net',commission_bps=5,slippage_bps=3)
    job=dict(engine='minermaster',dataset_id=rec['id'],dataset_version='v',fields=['bid_sz_1','ask_sz_1'],
        input_start='2025-01-01',all_symbols=True,idea='fixed',memory_mb=2048,time_budget=300,
        max_candidates=2,max_calls=1,screen_blocks=4,research=dict(version=5,selection_version=policy,horizons=[1,5]),
        evaluation=asdict(cfg),l1=dict(mode=mode,version=2,stamp='end',unit='shares',
        windows=['all','tail'],methods=['mean'],formula='div(sub(bid_sz_1,ask_sz_1),add(bid_sz_1,ask_sz_1))'))
    from minermaster.research_input import prepare
    plan,_=prepare(store,job,materialize=False)
    assert plan['timestamps']==40
    coord=tasks.Coordinator(store,resource_pool=tasks.ResourcePool(limit_mb=8192))
    coord.close()
    t=coord.submit(job)
    tasks.run_job(tmp_path,t['id'])
    t=store.get('task',t['id'])
    assert t['status']=='completed',t.get('error')
    if mode=='factor_daily':
        assert t['result_ids'],store.list('node')
        r=independent_report(store,t['result_ids'][0],Meter(Budget(memory_mb=2048)))
        if policy:
            assert r['report']['adjusted_ic']==r['report']['ic']
        assert r['report']['l1_choice']['window'] in ['all','tail']
    else:
        r=t['intraday'][0]
        assert not r.get('rejected'), r.get('rejected')
        assert r['test']['5']['n']==32*234*10
        assert len(r['simulation']['history'])==32
    if policy:
        ev=(store.get('factor',t['result_ids'][0]) if mode=='factor_daily' else r)['training_choice']
        assert len(ev['points'])==5 and ev['ranking'][0]['h']==ev['h']
        print(mode,'reads',len(reads),ev['h'],ev['direction'],ev['ranking'][0])



def test_handoff_abort(tmp_path,monkeypatch):
    from minermaster import l1_input,l1_handoff,resources
    store=Workspace(tmp_path)
    def broken(*args,**kw):
        yield pd.DataFrame({'x':[1]})
        raise InterruptedError()
    monkeypatch.setattr(l1_input,'batches',broken)
    with pytest.raises(InterruptedError):
        list(l1_handoff.handoff(store,dict(id='x',version='v',mapping={},source_files=[]),
            Meter(Budget(memory_mb=1024)),['x'],None,None,None,spec={},price='x',consume=False,context=[]))
    assert not list(store.path('cache').glob('l1-*'))
    meter=Meter(Budget(memory_mb=8192))
    monkeypatch.setattr(resources,'commit_available',lambda:None)
    meter.enable_l1()
    with pytest.raises(resources.BudgetExceeded,match='8 GiB'):
        meter.check(8192*resources.MIB)


def test_window_and_no_future():
    from minermaster.formula import Runtime
    rt=Runtime()
    d=rt.parse('ts_mean(bid, 3)',['bid'])
    a=pd.DataFrame({'s':np.arange(237,dtype=float)})
    v=ls.signal(rt,d,{'bid':a})
    assert v.iloc[120:122].isna().all().all()
    assert ls.aggregate(v,{},'tail','mean').iloc[0]==220.5
    a.iloc[123:]=0
    pd.testing.assert_frame_equal(v.iloc[:123],ls.signal(rt,d,{'bid':a}).iloc[:123])


def test_no_trade():
    p=pd.DataFrame(10.,index=range(240),columns=list('abcde'))
    data=dict(last_px=p,prev_close=p,bid_px_1=p,ask_px_1=p,bid_sz_1=p,ask_sz_1=p)
    b=ls.Ledger(EvaluationConfig(reference_price='last_px'),dict(unit='shares'))
    b.day(pd.Timestamp('2025-01-01'),p,data,5,1)
    assert b.report()['excess']==b.report()['turnover']==0
