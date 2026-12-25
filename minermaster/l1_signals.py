"""V2 L1 research. Each input block covers one exchange date."""
from itertools import product
import numpy as np
import pandas as pd

from .evaluation import utc, row_correlations
from .formula import panels
from .resources import Meter, Budget
from .stock_universe import StockUniverse, universe_version
from .ingestion import indexed_sources
from .l1_input import batches
from .l1_handoff import handoff

BOOK = ['bid_px_1','ask_px_1','bid_sz_1','ask_sz_1','prev_close']
WINDOWS = {'all':(0,240),'open':(0,30),'tail':(210,240)}


def window(name):
    if name in WINDOWS:
        return WINDOWS[name]
    a,b = map(int,name.split('-'))
    if not 0 <= a < b <= 240:
        raise ValueError('交易分钟区间越界')
    return a,b


def validate(spec, job, cfg, available):
    if (spec.get('mode') not in ('factor_daily','intraday') or spec.get('rules')
            or job.get('auxiliary_sources') or cfg.execution_delay < 1
            or cfg.mode != 'cross_sectional' or (job.get('research') or {}).get('version') != 5
            or not job.get('input_start') or not (job.get('symbols') or job.get('all_symbols'))):
        raise ValueError('L1 第二版需要两段截面研究、股票范围和至少一根执行延迟，不接受旧字段聚合')
    if cfg.timezone!='Asia/Shanghai' or job.get('memory_mb',8192)>8192:
        raise ValueError('L1 使用上海交易日，内存上限 8192 MiB')
    if not isinstance(spec.get('formula',''),str) or not isinstance(spec.get('inventory',{}),dict):
        raise ValueError('公式需为文本，持仓需为证券到股数的映射')
    if spec.get('formula','').strip():
        from .formula import Runtime
        parsed=Runtime().parse(spec['formula'].strip(),job['fields'])
        if not parsed.fields:
            raise ValueError('分钟公式必须引用研究字段')
    if spec.get('minutes',240) not in (237,240):
        raise ValueError('交易分钟数只允许 237 或 240')
    if spec.get('stamp') not in ('start','end') or spec.get('unit','unknown') not in ('unknown','shares','lots'):
        raise ValueError('请确认分钟时间戳和数量口径')
    if not 0 < spec.get('base',.8) <= 1 or not 0 < spec.get('tilt',.2) <= 1:
        raise ValueError('底仓和偏离比例须在 (0,1] 内')
    if spec['mode']=='factor_daily':
        if not spec.get('windows') or not spec.get('methods'):
            raise ValueError('请选择分钟区间与归约方式')
        for w in spec['windows']:
            if w not in WINDOWS and window(w)[1]>spec.get('minutes',240):
                raise ValueError('自定义区间超出截止分钟')
        if set(spec['methods'])-{'mean','std','last','weighted'} or ('weighted' in spec['methods'] and 'delta_volume' not in available):
            raise ValueError('无效归约或缺少增量成交量')
    return spec


def grid(day, stamp):
    offset = int(stamp=='end')
    return (day + pd.to_timedelta(np.r_[570:690,780:900]+offset,unit='m')).tz_convert('UTC')


def stream(store,job,cfg,meter,phase,consume=True):
    meter.enable_l1()
    spec=job['l1']
    rec=indexed_sources(store,store.get('dataset',job['dataset_id']),meter)
    version=universe_version(store,rec)
    if job.get('stock_universe') and job['stock_universe']!=version:
        raise ValueError('股票状态版本变化')
    universe=StockUniverse(version,meter) if version else None
    available={f['mapped_to'] for f in rec['fields']}
    extra=BOOK if spec['mode']=='intraday' else (['delta_volume'] if 'weighted' in spec['methods'] else [])
    cols=list(dict.fromkeys(['timestamp','symbol',cfg.reference_price,*job['fields'],
                             *(k for k in extra+['long_stale'] if k in available)]))
    lo,hi={'training':(job['input_start'],cfg.train_end),'test':(cfg.test_start,cfg.test_end),
           'holdout':(cfg.report_start,cfg.report_end)}[phase]
    args=(store,rec,meter,cols,utc(lo),utc(hi),job.get('symbols'))
    opts=dict(spec={**spec,'mode':'minute'},price=cfg.reference_price)
    frames=(handoff(*args,**opts,context=['minute-v2',version],consume=consume)
            if phase=='training' and rec.get('storage_mode')=='external' else batches(*args,**opts))
    meter.l1_universe=universe
    parts=[]
    current=None
    def finish():
        frame=pd.concat(parts,ignore_index=True)
        if universe:
            frame=universe.apply(frame,frame.timestamp.notna())
        mask=frame.get('_research_eligible',pd.Series(True,index=frame.index))
        if 'long_stale' in frame:
            mask=mask & frame.long_stale.eq(0)
        return frame.loc[mask].copy()
    for piece in frames:
        for day,part in piece.groupby(piece.timestamp.dt.tz_convert('Asia/Shanghai').dt.normalize()):
            if current is not None and current!=day:
                yield current,finish()
                parts.clear()
            current=day
            parts.append(part)
    if parts:
        yield current,finish()


def minute_fields(day,frame,spec):
    idx=grid(day,spec['stamp'])[:spec.get('minutes',240)]
    frame=frame[frame.timestamp.isin(idx)]
    if frame.empty:
        raise ValueError('当日缺少有效交易分钟 '+str(day.date()))
    data=panels(frame,[k for k in frame if k not in ('timestamp','symbol','_research_eligible')])
    return {k:v.reindex(idx) for k,v in data.items()}


def signal(runtime,definition,data):
    xs={k:data[k] for k in definition.fields}
    valid=np.logical_and.reduce([x.notna().to_numpy() for x in xs.values()])
    out=[]
    for sl in (slice(0,120),slice(120,240)):
        v=runtime.compute(definition.expression,{k:x.iloc[sl] for k,x in xs.items()},definition.versions)
        out.append(v)
    return pd.concat(out).where(valid).replace([np.inf,-np.inf],np.nan)


def aggregate(x,data,w,m):
    a,b=window(w)
    if w=='tail':
        a,b=len(x)-30,len(x)
    part=x.iloc[a:b]
    if m=='weighted':
        weight=data['delta_volume'].iloc[a:b].where(part.notna())
        weight=weight.where(weight>0)
        return (part*weight).sum()/weight.sum(min_count=1)
    if m=='last':
        return part.iloc[-1]
    return getattr(part,m)()


def preflight(store,job,cfg,meter,progress):
    dates=[]
    symbols=set()
    rows=0
    for day,frame in stream(store,job,cfg,meter,'training',False):
        meter.check(int(frame.memory_usage(deep=True).sum())*3)
        data=minute_fields(day,frame,job['l1'])
        if not data[cfg.reference_price].iloc[-1].notna().any() and job['l1']['mode']=='factor_daily':
            raise ValueError('当日截止分钟无报价，请核对 14:57 / 15:00 设置 '+str(day.date()))
        dates.append(str(day.date()))
        symbols.update(data[cfg.reference_price].columns)
        rows+=len(frame)
        meter.check()
        if progress:
            progress(dict(phase='market',rows=rows,days=len(dates)))
    if not rows:
        raise ValueError('没有可用分钟')
    return dict(phase='training',available_warmup_bars=0,
                stock_universe=dict(meter.l1_universe.counts) if meter.l1_universe else {},
                simulation_warning=('盘口单位未确认，仅预测诊断' if job['l1']['mode']=='intraday'
                                    and job['l1'].get('unit','unknown')=='unknown' else None),l1=job['l1'],rows=rows,symbols=sorted(symbols),timestamps=len(dates),
                start=job['input_start'],end=cfg.train_end,columns=job['fields'],auxiliary_sources=[],
                effective_range=dict(first=dates[0],last=dates[-1]),read_metrics=meter.report()),None

def diagnostic(x,p,h,cfg):
    entry=p.shift(-cfg.execution_delay)
    y=p.shift(-cfg.execution_delay-h)/entry-1
    result=[]
    for rank in (False,True):
        ic=row_correlations(x,y,cfg.min_samples,ranks=rank).dropna()
        result.append(float(ic.mean()) if len(ic) else None)
    return result+[int((x.notna()&y.notna()).sum().sum())]


def summarize(days):
    values=pd.DataFrame(days,columns=['ic','rank','n'])
    def mean(k):
        return float(values[k].mean()) if values[k].count() else None
    std=values.ic.std()
    return dict(ic=mean('ic'),rank=mean('rank'),icir=mean('ic')/std if std>0 else None,n=int(values.n.sum()))


class Ledger:
    def __init__(self,cfg,spec):
        self.cfg,self.spec=cfg,spec
        self.history=[]
        self.prev={}
        self.error=None
        self.rejects=0
        self.reasons={'报价缺失或无效':0,'可卖库存不足':0,'现金不足':0,'盘口或交易单位限制':0}
        self.turn=0
        self.unit={'lots':100,'shares':1}.get(spec.get('unit'))

    def day(self,day,x,data,h,direction):
        if self.error:
            return
        if not self.unit or not set(BOOK)<=data.keys():
            self.error='数量单位未确认或缺少盘口与昨收字段'
            return
        if not ((data['bid_px_1']>0)&(data['ask_px_1']>=data['bid_px_1'])).any().any():
            self.error='无有效买卖一档，无法模拟成交'
            return
        p=data[self.cfg.reference_price]
        prior=data['prev_close'].iloc[0].dropna()
        if not self.history:
            prior=prior[prior>0]
            capital=self.cfg.capital
            if not len(prior):
                self.error='缺少期初昨收'
                return
            self.base=(capital*self.spec.get('base',.8)/len(prior)/prior//100*100)
            self.base=self.base[self.base>0]
            if self.spec.get('inventory'):
                self.base=pd.Series(self.spec['inventory'],dtype=float)
            if self.base.empty or not self.base.index.isin(prior.index).all() or (self.base<=0).any() or (self.base%100).any():
                self.error='期初持仓或价格无效'
                return
            self.pos=self.base.copy()
            self.cash=self.initial=capital-self.base.dot(prior[self.base.index])
            if self.cash<0:
                self.error='期初持仓超出资金'
                return
        keys=self.base.index
        close=p.iloc[-1].reindex(keys)
        bad=prior.reindex(keys).isna()|close.isna()
        if self.history:
            bad |= (prior.reindex(keys)-self.prev).abs()>0.005
        if bad.any():
            self.error=f'{day.date()} 昨收差异或持仓缺价 '+','.join(map(str,keys[bad][:20]))
            return
        self.prev=close
        sellable=self.pos.copy()
        rate=(self.cfg.commission_bps+self.cfg.slippage_bps)/10000 if self.cfg.cost_mode=='net' else 0
        step=(self.base*self.spec.get('tilt',.2)//100)*100
        for i in [*range(self.cfg.execution_delay,len(p)-1,h),len(p)-1]:
            rank=(x.iloc[i-self.cfg.execution_delay].reindex(keys)*direction).rank(pct=True)
            target=self.base if i==len(p)-1 else self.base+step*(rank.gt(.8).astype(int)-rank.le(.2).astype(int))
            diff=target-self.pos
            for side,sign in [('bid',-1),('ask',1)]:
                for k in keys[diff*sign>0]:
                    price=data[side+'_px_1'].at[p.index[i],k]
                    size=data[side+'_sz_1'].at[p.index[i],k]*self.unit
                    if not (np.isfinite(price) and price>0 and np.isfinite(size) and size>0 and
                            0<data['bid_px_1'].iat[i,p.columns.get_loc(k)]<=data['ask_px_1'].iat[i,p.columns.get_loc(k)]):
                        self.reasons['报价缺失或无效']+=1
                        self.rejects+=1
                        continue
                    limit=sellable[k] if sign<0 else self.cash/(price*(1+rate))
                    qty=min(abs(diff[k]),size,limit)//100*100
                    if qty<abs(diff[k]):
                        self.rejects+=1
                        reason=('可卖库存不足' if sign<0 else '现金不足') if limit<size else '盘口或交易单位限制'
                        self.reasons[reason]+=1
                    self.pos[k]+=sign*qty
                    if sign<0:
                        sellable[k]-=qty
                    self.cash-=qty*price*(sign+rate)
                    self.turn+=qty*price
        self.history.append(dict(date=str(day.date()),strategy=self.cash+self.pos.dot(close),
                                 base=self.initial+self.base.dot(close),residual=float((self.pos-self.base).abs().sum())))

    def report(self):
        if self.error or not self.history:
            return dict(error=self.error or '无有效交易日')
        nav=pd.Series([self.cfg.capital]+[r['strategy'] for r in self.history])
        return dict(history=self.history,excess=self.history[-1]['strategy']-self.history[-1]['base'],
                    turnover=self.turn/self.cfg.book_size/len(self.history),rejected=self.rejects,reasons=self.reasons,
                    annual=(nav.iloc[-1]/nav.iloc[0])**(252/len(self.history))-1,
                    drawdown=float((1-nav/nav.cummax()).max()))


def daily(store,job,cfg,meter,phase,runtime,choices,guard):
    from concurrent.futures import ThreadPoolExecutor
    prices=[]
    series=[[] for _ in choices]
    workers=1 if job['l1'].get('parallelism')=='serial' else min(6 if job['l1'].get('parallelism')=='fast' else 4,len({d.id for d,_,_ in choices}))
    meter.daily_workers=workers
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for day,frame in stream(store,job,cfg,meter,phase):
            guard()
            data=minute_fields(day,frame,job['l1'])
            stamp=day.tz_convert('UTC')+pd.Timedelta(hours=7)
            price=data[cfg.reference_price].iloc[-1].rename(stamp)
            prices.append(price)
            meter.check(price.size*240*8*(12*workers+len(data)))
            unique={d.id:d for d,w,m in choices}
            def calc(d):
                return signal(runtime,d,data)
            for key,x in zip(unique,pool.map(calc,unique.values())):
                for i,(d,w,m) in enumerate(choices):
                    if d.id==key:
                        series[i].append(aggregate(x,data,w,m).rename(stamp))
    meter.check(len(prices)*max((len(x) for x in prices),default=0)*32*(1+len(series)))
    if not prices:
        raise ValueError('阶段内没有有效分钟')
    p=pd.DataFrame(prices).sort_index(axis=1)
    if not p.count().sum():
        raise ValueError('截止分钟无有效报价，请核对时段')
    p.attrs['stock_universe']=True
    values=[pd.DataFrame(s).reindex_like(p).where(p.notna()) for s in series]
    for v in values:
        v.attrs['preserve_missing']=True
    scope=store.cache_key([job['dataset_version'],job.get('stock_universe'),job['l1']['mode'],
                           job['l1']['stamp'],job['l1'].get('minutes',240),cfg.reference_price,job.get('symbols')])
    plan=dict(phase=phase,start=job['input_start'],end=cfg.train_end if phase=='training' else cfg.test_end,
              frequency='1d',l1=job['l1'],columns=job['fields'],warmup_bars=120,price=cfg.reference_price,
              symbols=list(p.columns),rows=int(p.count().sum()),timestamps=len(p),auxiliary_sources=[],
              input_fingerprint=scope,read_metrics=meter.report(),input_cache_hit=getattr(meter,'input_cache_hit',False),
              effective_range=dict(first=str(p.index[0]),last=str(p.index[-1])))
    return plan,p,values


def minute_selection(store, job, cfg, meter, runtime, choices, protocol, daily_rows, hypotheses):
    from dataclasses import replace
    from .training_choice import prepare, decide, Unresolved
    dates = list(daily_rows)
    groups = np.array_split(np.arange(len(dates)), job.get('screen_blocks', 4))
    if any(not len(group) for group in groups):
        raise ValueError('分钟训练日期不足')
    block = {dates[j]:k for k,g in enumerate(groups) for j in g}
    evidence, books, selected = {}, {}, {}
    spec = job['l1']
    unknown = spec.get('unit','unknown') == 'unknown'
    for i, hypothesis in enumerate(hypotheses):
        parts = [{h:pd.DataFrame([daily_rows[dates[j]][i][h] for j in g],
                                 index=[dates[j] for j in g], columns=['common','holding','marginal'])
                  for h in daily_rows[dates[0]][i]} for g in groups]
        try:
            ev = prepare(parts, protocol, cfg, (hypothesis or {}).get('expected_direction'))
        except Unresolved as exc:
            selected[i] = exc.evidence
            continue
        evidence[i] = ev
        if not unknown and not protocol.fixed_horizon:
            for fold in ev['folds']:
                books[i,fold['block']] = [(h,d,Ledger(replace(cfg,cost_mode='net'),spec))
                                            for h,d,_ in fold['choices']]
    if books:
        observed = []
        for day, frame in stream(store,job,cfg,meter,'training'):
            meter.check()
            observed.append(day)
            k = block[day]
            if not k:
                continue
            data = minute_fields(day,frame,spec)
            for i in evidence:
                batch = books[i,k]
                if batch:
                    x = signal(runtime,choices[i][0],data)
                    for h,d,book in batch:
                        book.day(day,x,data,h,d)
        if observed != dates:
            raise ValueError('分钟训练重读交易日期发生变化，停止冻结')
    for i,ev in evidence.items():
        results = {}
        error = '数量单位未确认' if unknown else None
        for k in range(1,len(groups)):
            for h,d,book in books.get((i,k),[]):
                report = book.report()
                if report.get('error'):
                    error = report['error']
                    continue
                excess = [row['strategy']-row['base'] for row in report['history']]
                results.setdefault(h,{})[k] = (np.diff([0,*excess])/cfg.capital,report['turnover'])
        try:
            decide(ev,protocol,cfg,results,error)
            ev.update(interval=ev['h'],schedule='inventory',unit='minute')
            selected[i] = ev
        except Unresolved as exc:
            selected[i] = exc.evidence
    return selected


def run(store,job,cfg,record):
    import time
    from .formula import Runtime,builtin_catalog
    from .llm import DeepSeek
    from .research_run import validate_candidates
    from .library import FactorLibrary
    from . import screening
    from .research_protocol import ResearchProtocol
    tid=job['id']
    spec=job['l1']
    meter=Meter(Budget(memory_mb=min(8192,job['memory_mb']),seconds=job['time_budget'],scan_bytes=None),
                cancelled=lambda:store.get('task',tid)['status'] in ('cancelled','cancelling'))
    meter.enable_l1()
    guard=meter.check
    runtime=Runtime(store)
    protocol=ResearchProtocol(**job['research'])
    is_daily=spec['mode']=='factor_daily'
    options=list(product(spec['windows'],spec['methods'])) if is_daily else [(None,None)]
    llm=DeepSeek(store,tid,max_calls=job['max_calls'])
    llm.structured=True
    fixed=spec.get('formula','').strip()
    if fixed:
        branches=[dict(name='指定公式',expression=fixed)]
    else:
        response=llm.propose(job['idea']+' 按分钟计算，禁止未来数据。每条分支可附 window 和 method，允许组合为 '+str(options),
                             job['fields'],builtin_catalog())
        branches=response['branches']
        job['refined_hypothesis']=response['hypothesis']
    choices=[]
    from .llm import economic_hypothesis
    from .training_choice import curves
    hypotheses=[]
    names=[]
    seen=set()
    options=list(dict.fromkeys(options))
    for j in range(len(options)):
        if len(choices)>=job['max_candidates']:
            break
        for i,b in enumerate(branches):
            if len(choices)>=job['max_candidates']:
                break
            try:
                d=runtime.parse(b['expression'],job['fields'],job.get('operator_versions',{}))
                if not d.fields:
                    continue
            except (ValueError,SyntaxError):
                continue
            preferred=(b.get('window'),b.get('method'))
            offset=options.index(preferred) if preferred in options else i
            w,m=options[(offset+j)%len(options)]
            if (d.id,w,m) not in seen and len(choices)<job['max_candidates']:
                choices.append((d,w,m))
                hypotheses.append(economic_hypothesis(b))
                names.append(b['name'])
                seen.add((d.id,w,m))
    if not choices:
        raise ValueError('无有效分钟表达式')
    ids=[]
    if is_daily:
        before=time.monotonic()
        plan,p,values=daily(store,job,cfg,meter,'training',runtime,choices,guard)
        job['stage_seconds']={'minute_aggregation':time.monotonic()-before}
        job['input_plan']=plan
        store.put('task',job)
        dataset={**record,'frequency':'1d','l1_scope':plan['input_fingerprint']}
        library=FactorLibrary(store)
        history=screening.peers(store,dataset,cfg)
        from .research import Bandit
        bandit=Bandit(dict.fromkeys(names),job.get('exploration',1.4))
        pending=list(range(len(choices)))
        while pending:
            name,_=bandit.choose({names[i] for i in pending})
            index=next(i for i in pending if names[i]==name)
            pending.remove(index)
            d,w,m=choices[index]
            x=values[index]
            choice=dict(window=w,method=m)
            audit,error=screening.sample(runtime,d,{'_minute_value':x},p,set(),cfg,protocol.training_horizons,
                                         job,library,history,guard)
            node=store.put('node',dict(task_id=tid,expression=d.expression,fields=list(d.fields),screen=audit,
                          economic_hypothesis=hypotheses[index],screen_error=error,status='completed',score=0,branch_id=name,round=1,l1_choice=choice))
            if not error:
                submission={**job,'l1':{**spec,'choice':choice},'research':{**job['research'],'tune_parameters':False}}
                results,_=validate_candidates(store,submission,dataset,[(d,node['id'])],guard,
                    training_panels=({**plan,'l1':submission['l1']},{cfg.reference_price:p,'_execution_quotes':p,'_minute_value':x}))
                ids.extend(results)
            bandit.observe(name,store.get('node',node['id'])['score'])
        job['l1_rewards']={k:v['mean'] for k,v in bandit.arms.items()}
        ids=screening.finalize(library,ids,p,dataset,cfg,guard)
    else:
        trials=[]
        daily_rows={}
        for phase in ('training','test'):
            phase_start=time.monotonic()
            diagnostics=[{h:[] for h in protocol.horizons} for _ in choices]
            for day,frame in stream(store,job,cfg,meter,phase):
                guard()
                data=minute_fields(day,frame,spec)
                for i,(d,_,_) in enumerate(choices):
                    if phase=='test' and trials[i].get('rejected'):
                        continue
                    x=signal(runtime,d,data)
                    if phase=='training' and protocol.selection_version:
                        periods=[protocol.fixed_horizon] if protocol.fixed_horizon else protocol.horizons
                        rows=curves(x,data[cfg.reference_price],periods,cfg,meter,minute=True)
                        daily_rows.setdefault(day,[]).append({h:tuple(row.iloc[0]) for h,row in rows.items()})
                    for h in protocol.horizons:
                        diagnostics[i][h].append(diagnostic(x,data[cfg.reference_price],h,cfg))
                    if phase=='test':
                        ledgers[i].day(day,x,data,trials[i]['horizon'],trials[i]['direction'])
            if phase=='training' and protocol.selection_version:
                selections=minute_selection(store,job,cfg,meter,runtime,choices,protocol,daily_rows,hypotheses)
                daily_rows.clear()
            job.setdefault('stage_seconds',{})[phase]=time.monotonic()-phase_start
            for i,stat in enumerate(diagnostics):
                stats={h:summarize(v) for h,v in stat.items()}
                if phase=='training':
                    if protocol.selection_version:
                        ev=selections[i]
                        trials.append(dict(expression=choices[i][0].expression,versions=choices[i][0].versions,
                                           horizon=ev.get('h'),direction=ev.get('direction'),training=stats,
                                           training_choice=ev,rejected=ev.get('reason')))
                        continue
                    valid=[h for h in protocol.training_horizons if stats[h]['ic'] is not None]
                    if not valid:
                        raise ValueError('分钟训练标签覆盖不足')
                    h=protocol.fixed_horizon or max(valid,key=lambda k:abs(stats[k]['ic']))
                    trials.append(dict(expression=choices[i][0].expression,versions=choices[i][0].versions,
                                       horizon=h,direction=protocol.fixed_direction or (1 if stats[h]['ic']>=0 else -1),training=stats))
                elif not trials[i].get('rejected'):
                    for row in stats.values():
                        if row['ic'] is not None:
                            row['adjusted_ic']=row['ic']*trials[i]['direction']
                    trials[i].update(test=stats,simulation=ledgers[i].report())
            if phase=='training':
                job['phase']='frozen_test'
                job['intraday']=trials
                store.put('task',job)
                if all(t.get('rejected') for t in trials):
                    break
                ledgers=[Ledger(cfg,spec) for _ in choices]
                for trial,book in zip(trials,ledgers):
                    ev=trial.get('training_choice',{})
                    if ev.get('source')=='仅预测诊断':
                        book.error=ev['warning']
    guard()
    job['l1_metrics']=meter.report()
    job.update(status='completed',phase='complete',completed_candidates=len(choices),result_ids=ids,
               peak_rss=meter.peak_rss,llm_calls=llm.calls,llm_tokens=llm.tokens,finished_at=time.time(),elapsed_seconds=time.time()-job['started_at'])
    store.put('task',job)

