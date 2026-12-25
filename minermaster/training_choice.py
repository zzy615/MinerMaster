"""Training-only annualized net selection. Store scalar evidence, never raw panels."""
from dataclasses import replace
import numpy as np
import pandas as pd

from .evaluation import backtest, finite, row_correlations, utc


class Unresolved(ValueError):
    def __init__(self, reason, evidence):
        super().__init__(reason)
        self.evidence = dict(evidence, reason=reason)


def curves(x, p, periods, cfg, meter, minute=False):
    # A common name/date must have all entry and exit quotes.
    meter.check(p.size * 96)
    p = p.where(p.gt(0) & np.isfinite(p))
    def correlate(target):
        if cfg.mode == 'time_series':
            return x.rolling(cfg.ic_window, min_periods=cfg.min_samples).corr(target).mean(axis=1)
        return row_correlations(x, target, cfg.min_samples)
    d = cfg.execution_delay
    entry = p.shift(-d)
    mask = x.notna() & entry.notna()
    for h in periods:
        if not minute:
            meter.check()
        mask &= p.shift(-d-h).notna()
    rows = {}
    for h in periods:
        if not minute:
            meter.check(p.size * 96)
        end = p.shift(-d-h)
        target = end / entry - 1
        marginal = end / p.shift(1-d-h) - 1
        common = correlate(target.where(mask))
        raw = correlate(target)
        decay = correlate(marginal)
        rows[h] = pd.DataFrame(dict(common=common, holding=raw, marginal=decay))
    joint = pd.concat([r.common for r in rows.values()], axis=1).notna().all(axis=1)
    for h,row in rows.items():
        row.loc[~joint, 'common'] = np.nan
        if minute:
            rows[h] = pd.DataFrame([row.mean()], index=[p.index[0]])
    return rows


def prepare(parts, protocol, cfg, expected):
    hs = sorted(parts[0])
    ev = dict(version=1, expected=expected, delay=cfg.execution_delay, points=[], folds=[], ranking=[],
              commission_bps=cfg.commission_bps, slippage_bps=cfg.slippage_bps,
              locked_direction=protocol.fixed_direction, locked_horizon=protocol.fixed_horizon)
    for h in hs:
        data = pd.concat([part[h] for part in parts])
        blocks = []
        for part in parts:
            s = part[h].common
            blocks.append(dict(start=str(s.index[0]), end=str(s.index[-1]), n=int(s.count()),
                               ic=finite(s.mean()) if s.count() >= cfg.min_samples else None))
        v = finite(data.common.mean())
        ev['points'].append(dict(h=h, common=v, holding=finite(data.holding.mean()),
                                 marginal=finite(data.marginal.mean()), n=int(data.common.count()),
                                 holding_n=int(data.holding.count()), marginal_n=int(data.marginal.count()),
                                 blocks=blocks))
    def shortlist(k):
        candidates = []
        for point in ev['points']:
            h = point['h']
            s = pd.concat([part[h].common for part in parts[:k]])
            mean = finite(s.mean())
            block = point['blocks'][:k]
            ok = bool(mean and all(b['ic'] is not None for b in block)
                      and sum(b['ic']*mean > 0 for b in block) > k/2)
            if k == len(parts):
                point['stable'] = ok
            if ok and protocol.fixed_horizon in (None,h):
                candidates.append((h, protocol.fixed_direction or (1 if mean>0 else -1), abs(mean)))
        return sorted(candidates,key=lambda r:(-r[2],r[0]))[:3]
    for k in range(1,len(parts)):
        ev['folds'].append(dict(block=k, choices=shortlist(k)))
    ev['finalists'] = shortlist(len(parts))
    if not ev['finalists']:
        raise Unresolved('共同样本不足或分段方向不稳定',ev)
    return ev


def decide(ev, protocol, cfg, results, diagnostic=None):
    for fold in ev['folds']:
        fold['net'] = []
        for h,d,_ in fold['choices']:
            if fold['block'] in results.get(h,{}):
                returns, turnover = results[h][fold['block']]
                fold['net'].append(dict(h=h,direction=d,n=len(returns),mean=finite(np.mean(returns)),
                                        turnover=finite(turnover)))
    if diagnostic or protocol.fixed_horizon:
        h,d,_ = ev['finalists'][0]
        ev['source'] = '人工锁定' if protocol.fixed_horizon else '仅预测诊断'
        ev['warning'] = diagnostic
    else:
        # Compare only folds where each candidate was shortlisted before scoring.
        eligible = [(h,d) for h,d,_ in ev['finalists'] if len(results.get(h,{}))>=2]
        shared = set.intersection(*(set(results[h]) for h,_ in eligible)) if eligible else set()
        if len(shared)<2:
            raise Unresolved('共同前推折不足两折',ev)
        for h,d in eligible:
            pairs = [results[h][k] for k in sorted(shared)]
            r = np.concatenate([a for a,b in pairs])
            if len(r)<2 or not np.isfinite(r).all() or r.std(ddof=1)<=1e-12:
                continue
            ev['ranking'].append(dict(h=h,direction=d,sharpe=float(r.mean()/r.std(ddof=1)*np.sqrt(252)),
                                      turnover=float(np.mean([b for a,b in pairs])),folds=sorted(shared)))
        ev['ranking'].sort(key=lambda row:(-row['sharpe'],row['turnover'],row['h']))
        if not ev['ranking']:
            raise Unresolved('前推净收益无有效 Sharpe',ev)
        winner=ev['ranking'][0]
        h,d=winner['h'],winner['direction']
        ev['source']='训练前推净 Sharpe'
        if winner['sharpe']<=0:
            ev['warning']='扣费后前推 Sharpe 非正'
    ev.update(schedule=cfg.schedule, interval=1 if cfg.schedule=='staggered' else h)
    for point in ev['points']:
        if not point['stable']:
            point['excluded']='样本不足或方向不稳定'
        elif point['h'] not in [a for a,_,_ in ev['finalists']]:
            point['excluded']='未入围或手动限定'
        elif not diagnostic and not protocol.fixed_horizon and not any(r['h']==point['h'] for r in ev['ranking']):
            point['excluded']='前推证据不足'
    chosen=next(point for point in ev['points'] if point['h']==h)
    inferred=1 if chosen['common']>0 else -1
    ev.update(h=h,inferred=inferred,direction=d,conflict=ev['expected'] in (1,-1) and ev['expected']!=inferred,
              override=d!=inferred,adjusted_ic=d*chosen['common'])
    return replace(protocol.execution(cfg,h),direction=d).validate()


def select_daily(value, prices, execution, task, cfg, protocol, meter, node):
    dates=prices.index[(prices.index>=utc(task['input_start'])) & (prices.index<=utc(cfg.train_end))]
    chunks=np.array_split(np.arange(len(dates)),task.get('screen_blocks',4))
    if any(not len(c) for c in chunks):
        raise Unresolved('训练日期不足',{})
    blocks=[dates[c] for c in chunks]
    periods = [protocol.fixed_horizon] if protocol.fixed_horizon else protocol.horizons
    parts=[curves(value.loc[ix],prices.loc[ix],periods,cfg,meter) for ix in blocks]
    expected=(node.get('economic_hypothesis') or {}).get('expected_direction')
    ev=prepare(parts,protocol,cfg,expected)
    results={}
    for fold in ([] if protocol.fixed_horizon else ev['folds']):
        k=fold['block']
        ix=blocks[k]
        for h,d,_ in fold['choices']:
            meter.check()
            if len(ix)<=h+cfg.execution_delay:
                continue
            local=replace(protocol.execution(cfg,h),direction=d,cost_mode='net',training_sample=True,
                          train_end=str(ix[-1]),test_start=str(ix[0]),test_end=str(ix[-1]),report_start='',report_end='')
            bt=backtest(value.loc[ix],execution.loc[ix],local,meter=meter,aligned=True,trade_details=False)
            results.setdefault(h,{})[k]=([x['value'] for x in bt['daily_returns']],bt['turnover'])
    return decide(ev,protocol,cfg,results),ev

