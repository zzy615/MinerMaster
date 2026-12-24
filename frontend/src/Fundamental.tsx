import {useState} from 'react';

type Row = Record<string, any>;
type Choice = {weight: number; periods: string};
export type Routes = Record<string, Choice>;
const labels: Record<string, string> = {
  quality: '纯基本面', valuation: '基本面估值', fusion: '基本面量价融合', event: '财报事件驱动',
};
const defaults: Routes = {
  quality: {weight: 25, periods: '20, 40, 60, 120'},
  valuation: {weight: 25, periods: '10, 20, 40, 60'},
  fusion: {weight: 30, periods: '5, 10, 20, 40'},
  event: {weight: 20, periods: '1, 5, 10, 20'},
};
const roles: Record<string, string> = {
  financial: '基本面分量', market: '量价分量', fusion: '融合信号', market_full: '全池量价基线',
};
const percent = (v: number | null) => v == null ? '—' : (v * 100).toFixed(2) + '%';

export function routePayload(routes: Routes) {
  return Object.fromEntries(Object.entries(routes).map(([key, choice]) => [key, {
    weight: choice.weight, horizons: choice.periods.split(/[,，\s]+/).filter(Boolean).map(Number),
  }]));
}

export function DirectionPicker({routes, change, plan}: {
  routes: Routes; change: (value: Routes) => void; plan: Row | null;
}) {
  const enabled = plan?.fundamental?.enabled || {};
  return <fieldset className="wide subpanel pit-picker">
    <legend>基本面研究方向</legend>
    <p className="subtitle">可多选。留空沿用常规挖掘。各方向先按权重探索，后续根据训练表现分配预算。</p>
    {Object.entries(labels).map(([key, label]) => {
      const choice = routes[key];
      const update = (edit: Partial<Choice>) => change({...routes, [key]: {...choice, ...edit}});
      return <div className="pit-option" key={key}>
        <label><input type="checkbox" checked={!!choice} onChange={event => {
          const next = {...routes};
          if (event.target.checked) next[key] = defaults[key];
          else delete next[key];
          change(next);
        }}/>{label}</label>
        {choice && <>
          <label>初始权重<input aria-label={label + '初始权重'} type="number" min="0.01" step="any" value={choice.weight}
            onChange={e => update({weight: Number(e.target.value)})}/></label>
          <label>预测周期 / 交易日<input aria-label={label + '预测周期'} value={choice.periods}
            onChange={e => update({periods: e.target.value})}/></label>
          <small>{enabled[key] ? '生效 ' + percent(enabled[key].weight) : plan?.fundamental?.unavailable[key]}</small>
        </>}
      </div>;
    })}
    {Object.keys(routes).length > 0 && <p>请在辅助数据中选择财务字段。估值需勾选总市值 marketValue（元）或 total_mv（万元）。</p>}
    {plan?.financial_schema && <div>
      <p>训练期 · 日线预热 {plan.warmup_bars} bar · 财报历史最多回看 {plan.financial_history.max_quarters} 季</p>
      {Object.entries(plan.financial_schema).map(([name, field]: [string, any]) =>
        <small className="block" key={name}>{name} ← {field.field} · {field.kind} · {field.unit} · {field.evidence}
          {' · 缺季 '}{plan.auxiliary_sources.find((s: Row) => s.dataset_id === field.source)?.quarter_gaps?.[name] ?? '—'}</small>)}
    </div>}
  </fieldset>;
}

export function DirectionSummary({task}: {task: Row}) {
  const plan = task.input_plan?.fundamental;
  if (!plan) return null;
  return <section className="card"><h2>方向探索</h2>
    {Object.entries(plan.enabled).map(([key, route]: [string, any]) => {
      const attempts = task.direction_attempts?.[key];
      return <p key={key}><strong>{labels[key]}</strong> · 初始 {percent(route.weight)} · {route.horizons.join(' / ')} 日
        {' · '}{attempts ? attempts.count + ' 次 · ' + attempts.reason : '探索中'}</p>;
    })}
    {Object.entries(plan.unavailable).map(([key, reason]) => <p key={key}>{labels[key]} · {String(reason)}</p>)}
  </section>;
}

export function FinancialEvidence({api, factorId, report}: {
  api: (path: string) => Promise<Row>; factorId: string; report: Row;
}) {
  const trace = report.financial_trace;
  const [symbol, setSymbol] = useState(trace?.first_symbol || '');
  const [day, setDay] = useState(trace?.first_day || '');
  const [sample, setSample] = useState<Row | null>(null);
  const [error, setError] = useState('');
  if (!trace) return null;
  async function query() {
    setSample(null);
    setError('');
    try {
      const args = new URLSearchParams({phase: trace.phase, symbol: symbol.trim(), day});
      setSample(await api('/factors/' + factorId + '/financial-sample?' + args));
    } catch (err) {setError((err as Error).message);}
  }
  return <section className="card">
    <h2>财报时点核查 · {trace.phase === 'test' ? '冻结测试' : trace.phase === 'holdout' ? '独立保留' : trace.phase === 'training' ? '训练' : '验证'}</h2>
    <p>{trace.events} 个披露事件 · {report.excluded_missing_signals} 个无效信号
      {trace.overlapping && ' · 相邻收益标签存在重叠'}</p>
    {Object.entries(trace.history).map(([name, value]) => <small className="block" key={name}>{name} · 回看 {String(value)} 季</small>)}
    <div className="formgrid">
      <label>股票代码<input value={symbol} onChange={e => setSymbol(e.target.value)}/></label>
      <label>信号日<input type="date" value={day} onChange={e => setDay(e.target.value)}/></label>
      <button className="secondary" type="button" onClick={query}>查询披露记录</button>
    </div>
    {error && <p role="alert">{error}</p>}
    {sample && <div className="subpanel"><strong>{sample.symbol} · {sample.day} · {sample.valid ? '信号有效' : sample.reason}</strong>
      {sample.details.map((row: Row) => <div key={row.field}>
        <p>{row.field} · {row.period} · {row.reason || '可用'} {row.available} {row.age != null && ' · 已过 ' + row.age + ' 个交易日'}</p>
        {row.inputs?.map((dep: Row, i: number) => <small className="block" key={i}>
          {dep.period} · {dep.available} · {dep.basis} · {dep.origin === 'original' ? '原值' : dep.origin}
        </small>)}</div>)}</div>}
    {!!report.comparison?.length && <><h3>融合增量对照</h3><div className="table-wrap"><table>
      <thead><tr><th>信号</th><th>有效样本</th><th>Pearson IC</th><th>扣费年化</th><th>日均换手</th><th>各组平均远期收益</th></tr></thead>
      <tbody>{report.comparison.map((row: Row) => <tr key={row.name}>
        <td>{roles[row.name]}{row.reason && <small className="block">{row.reason}</small>}</td>
        <td>{row.samples}</td><td>{row.ic?.toFixed(4) ?? '—'}</td><td>{percent(row.net_return)}</td><td>{percent(row.turnover)}</td>
        <td>{Object.values(row.group_returns).map(v => percent(v as number)).join(' / ')}</td>
      </tr>)}</tbody></table></div></>}
  </section>;
}
