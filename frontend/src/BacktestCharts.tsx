import {useEffect, useMemo, useRef, useState} from 'react';
import {FactorDecay} from './FactorDecay';
import {FinancialEvidence} from './Fundamental';
import {AdmissionChecks} from './AdmissionChecks';

type Point = {timestamp: string | null; value: number | null; initial?: boolean};
type DrawdownPoint = {timestamp: string | null; pnl: number; initial: boolean};
type Drawdown = {status: string; peak?: DrawdownPoint; trough?: DrawdownPoint; recovery?: DrawdownPoint | null};
type Curve = {label: string; points: Point[]; color: string; dash?: string};
type Row = Record<string, any>;
type Api = (path: string, method?: string) => Promise<any>;
const colors = ['#168364', '#435caa', '#b36026', '#8c3e82', '#356779', '#856816', '#786035'];
const fmt = new Intl.NumberFormat('zh-CN', {maximumFractionDigits: 3});

function TimeChart({curves, drawdown, label}: {curves: Curve[]; drawdown?: Drawdown; label: string}) {
  const container = useRef<HTMLDivElement>(null);
  const [size, setSize] = useState({width: 850, height: 315});
  const [cursor, setCursor] = useState<number | null>(null);
  useEffect(() => {
    const observer = new ResizeObserver(([item]) => {
      setSize({width: Math.max(220, item.contentRect.width), height: Math.max(210, item.contentRect.height)});
    });
    if (container.current) observer.observe(container.current);
    return () => observer.disconnect();
  }, []);
  const {width, height} = size;
  const left = width > 550 ? 76 : 54, right = width - 15, top = 16, bottom = height - 32;
  const count = curves[0]?.points.length || 0;
  const x = (index: number) => left + (right - left) * index / Math.max(1, count - 1);
  const plot = useMemo(() => {
    let low = Infinity, high = -Infinity;
    for (const curve of curves) for (const point of curve.points) {
      if (point.value != null) { low = Math.min(low, point.value); high = Math.max(high, point.value); }
    }
    if (!Number.isFinite(low)) return null;
    if (low === high) { const pad = Math.max(Math.abs(low) * .03, .01); low -= pad; high += pad; }
    const y = (value: number) => bottom - (value - low) / (high - low) * (bottom - top);
    const paths = curves.map(curve => {
      let next = 'M';
      return curve.points.map((point, i) => {
        if (point.value == null) { next = 'M'; return ''; }
        const segment = next + x(i).toFixed(2) + ',' + y(point.value).toFixed(2);
        next = 'L';
        return segment;
      }).join(' ');
    });
    return {low, high, y, paths};
  }, [curves, width, height]);
  const active = cursor == null ? null : Math.min(Math.max(0, cursor), count - 1);
  const indexOf = (point?: DrawdownPoint | null) => point?.initial ? 0 :
    point ? curves[0]?.points.findIndex(item => item.timestamp === point.timestamp) ?? -1 : -1;
  const start = indexOf(drawdown?.peak);
  const end = drawdown?.status === 'unrecovered' ? count - 1 : indexOf(drawdown?.recovery);
  const annotations = [
    {name: '峰值', point: drawdown?.peak}, {name: '谷底', point: drawdown?.trough},
    {name: '恢复', point: drawdown?.recovery},
  ];
  const ticks = [...new Set([0, Math.round((count - 1) / 2), count - 1])];
  return <><div className="research-chart" ref={container}>
    {plot && count ? <svg width={width} height={height} role="img" aria-label={label}
      tabIndex={0} onKeyDown={e => {
        if (e.key !== 'ArrowLeft' && e.key !== 'ArrowRight') return;
        e.preventDefault(); setCursor(Math.min(count - 1, Math.max(0, (active ?? 0) + (e.key === 'ArrowLeft' ? -1 : 1))));
      }} onPointerMove={e => {
        const hit = e.clientX - e.currentTarget.getBoundingClientRect().left;
        setCursor(Math.min(count - 1, Math.max(0, Math.round((hit - left) * (count - 1) / (right - left)))));
      }} onPointerLeave={() => setCursor(null)}>
      {start >= 0 && end >= start && <rect x={x(start)} y={top} width={Math.max(x(end) - x(start), 2)}
        height={bottom - top} fill="#bd4a3b" opacity=".10"/>}
      {[0, 1, 2, 3, 4].map(i => {
        const value = plot.low + (plot.high - plot.low) * i / 4;
        return <g key={i}><line x1={left} x2={right} y1={plot.y(value)} y2={plot.y(value)} stroke="#dce7e3" strokeDasharray="4 4"/>
          <text x={left - 6} y={plot.y(value) + 4} textAnchor="end" className="chart-label">
            {new Intl.NumberFormat('zh-CN', {notation: 'compact', maximumFractionDigits: 2}).format(value)}
          </text></g>;
      })}
      {curves.map((curve, i) => <path key={curve.label} d={plot.paths[i]} fill="none"
        stroke={curve.color} strokeWidth="2" strokeDasharray={curve.dash}/>)}
      {annotations.map(({name, point}) => {
        const index = indexOf(point);
        return point && index !== -1 ? <circle key={name} cx={x(index)} cy={plot.y(point.pnl)} r="5" fill="#b54130" stroke="white" strokeWidth="1.5"><title>{name}</title></circle> : null;
      })}
      {active != null && <line x1={x(active)} x2={x(active)} y1={top} y2={bottom} stroke="#4b615a" strokeDasharray="3 3"/>}
      {ticks.map((i, pos) => <text key={i} x={x(i)} y={height - 8}
        textAnchor={pos === 0 ? 'start' : pos === ticks.length - 1 ? 'end' : 'middle'} className="chart-label">
        {curves[0].points[i]?.timestamp?.slice(0, 10) || '期初'}
      </text>)}
    </svg> : <div className="empty">暂无所选曲线</div>}
  </div><p className="chart-note">{active == null || !curves.length ? '悬停或用方向键查看日期和数值' : <>
    {curves[0].points[active]?.timestamp || '期初'} · {curves.map(curve => {
      const value = curve.points[active]?.value;
      return curve.label + ' ' + (value == null ? '—' : fmt.format(value));
    }).join(' · ')}
  </>}</p></>;
}

export function StrategyPnl({strategy, currency, portfolio, color = colors[0]}: {
  strategy: Row; currency: string; portfolio?: string; color?: string;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const button = useRef<HTMLButtonElement>(null);
  const [expanded, setExpanded] = useState(false);
  const title = '策略累计 PnL · ' + currency + (portfolio ? ' · ' + portfolio : '');
  const plotLabel = (portfolio || '') + '累计损益和最大回撤';
  const curves = useMemo(() => [{label: '累计 PnL', color,
    points: [{timestamp: null, value: 0, initial: true}, ...(strategy.pnl || [])]}], [strategy.pnl, color]);
  const drawdown: Drawdown | undefined = strategy.drawdown;
  const summary = drawdown?.status === 'none' ? '无回撤' : !drawdown?.peak ? '回撤区间数据不可用' :
    '峰值 ' + (drawdown.peak.initial ? '期初' : drawdown.peak.timestamp?.slice(0, 10)) +
    ' · 谷底 ' + drawdown.trough?.timestamp?.slice(0, 10) +
    ' · ' + (drawdown.recovery ? '恢复 ' + drawdown.recovery.timestamp?.slice(0, 10) : '尚未恢复');
  useEffect(() => { if (expanded) dialog.current?.showModal(); }, [expanded]);
  const chart = () => <><TimeChart curves={curves} drawdown={drawdown} label={plotLabel}/><p>{summary}</p></>;
  return <section className="card">
    <div className="card-head"><h2>{title}</h2>
      <button type="button" className="secondary" ref={button} aria-label={portfolio ? '放大图表 · ' + portfolio : undefined}
        onClick={() => setExpanded(true)}>放大图表</button></div>
    {chart()}
    {expanded && <dialog className="chart-dialog" ref={dialog} aria-label={'放大的' + title} onClose={() => {
      setExpanded(false); button.current?.focus();
    }}>
      <div className="card-head"><h2>{title}</h2>
        <button type="button" className="secondary" onClick={() => dialog.current?.close()}>关闭</button></div>
      {chart()}
    </dialog>}
  </section>;
}

export function GroupNetValue({api, factorId, holdoutId}: {api: Api; factorId: string; holdoutId?: string}) {
  const [job, setJob] = useState<Row | null>(null);
  const [report, setReport] = useState<Row | null>(null);
  const [error, setError] = useState('');
  const [hidden, setHidden] = useState<string[]>([]);
  const [starting, setStarting] = useState(false);
  const route = '/factors/' + factorId + '/group-report' + (holdoutId ? '?holdout_id=' + encodeURIComponent(holdoutId) : '');
  useEffect(() => {
    let active = true;
    api(route).then(value => {if (active) setReport(value);}).catch(() => {});
    api(route.replace('/group-report', '/group-report-job')).then(value => {if (active) setJob(value);}).catch(() => {});
    return () => {active = false;};
  }, [route]);
  const pending = job && ['queued', 'running', 'cancelling'].includes(job.status);
  useEffect(() => {
    if (!pending) return;
    let active = true;
    const timer = window.setInterval(() => api('/data-jobs/' + job?.id).then(value => {
      if (active) setJob(value);
    }).catch(err => { if (active) { setError(err.message); setJob(null); } }), 800);
    return () => { active = false; window.clearInterval(timer); };
  }, [job?.id, !!pending]);
  useEffect(() => {
    if (!job) return;
    let active = true;
    if (job.status === 'completed') api(route).then(value => {
      if (active) setReport(value);
    }).catch(err => { if (active) setError(err.message); });
    if (['failed', 'cancelled', 'interrupted'].includes(job.status)) setError(job.error || '计算未完成');
    return () => { active = false; };
  }, [job?.status, job?.id, route]);
  const curves = useMemo(() => Object.entries(report?.curves || {}).map(([id, points], index) => ({
    id, label: '第 ' + id + ' 组', points: points as Point[], color: colors[index % colors.length],
  })), [report]);
  return <section className="card">
    <div className="card-head"><h2>分位数组合净值{holdoutId ? ' · 保留区间' : ''}</h2>
    {!report?.metrics && <button type="button" className="secondary" disabled={starting || !!pending} onClick={async () => {
      setStarting(true); setError('');
      try { setJob(await api(route, 'POST')); } catch (err) { setError((err as Error).message); }
      finally { setStarting(false); }
    }}>{starting || pending ? '计算中…' : report ? '补算分组指标' : '计算分位数净值'}</button>}</div>
    {error && <p role="alert">{error}</p>}
    {pending && <p role="status">后台{job.status === 'queued' ? '排队' : '计算'}中
      {job.progress?.seconds != null && ' · ' + fmt.format(job.progress.seconds) + ' 秒'}</p>}
    {!report && !pending && !error && <p className="subtitle">当前未加载分位数组合净值。</p>}
    {report && <>
      <p className="subtitle">独立等权多头 · 期初净值 1 · {report.cost_mode === 'net' ? '扣费净收益' : '毛收益'}</p>
      <div className="chart-legend">{curves.map(curve => <button type="button" className="secondary" key={curve.id}
        aria-pressed={!hidden.includes(curve.id)} onClick={() => setHidden(current => current.includes(curve.id) ?
          current.filter(id => id !== curve.id) : [...current, curve.id])}>
        <span style={{backgroundColor: curve.color}}/>{curve.label}
      </button>)}</div>
      <TimeChart curves={curves.filter(curve => !hidden.includes(curve.id))} label="分位数组合净值"/>
      {report.metrics && <div className="table-wrap"><table>
        <caption>{report.start} 至 {report.end}</caption>
        <thead><tr><th>组别</th><th>年化收益</th><th>Sharpe</th><th>最大回撤</th><th>日均换手</th></tr></thead>
        <tbody>{Object.entries(report.metrics).map(([group, row]) => <tr key={group}><td>第 {group} 组</td>
          {(['returns', 'sharpe', 'max_dd', 'turnover'] as const).map(key => {
            const value = (row as Row)[key];
            return <td key={key}>{value == null ? '未定义' : key === 'sharpe' ? fmt.format(value) : fmt.format(value * 100) + '%'}</td>;
          })}
        </tr>)}</tbody>
      </table></div>}
    </>}
  </section>;
}

export function HorizonChart({report, horizon}: {report: Row; horizon?: number}) {
  const [hidden, setHidden] = useState<string[]>([]);
  const data = report.horizon_statistics;
  const curves = useMemo(() => Object.entries(data?.periods || {}).map(([id, value], index) => ({
    id, label: id + ' bar', points: (value as Row).cumulative_ic as Point[],
    color: colors[index % colors.length],
    dash: [undefined, '6 3', '2 3'][Math.floor(index / colors.length) % 3],
  })), [data]);
  if (!data) return null;
  return <section className="card">
    <h2>累计 Pearson IC</h2>
    <p className="subtitle">{({admission_test:'测试集 · 准入筛选', independent_test:'历史独立测试',
      training:'训练内择参', validation:'验证择参', report_only:'独立保留'} as Row)[report.purpose] || '历史评估'}
      {horizon != null && ' · 主周期 ' + horizon + ' bar'}</p>
    <figure className="ic-figure">
    <div className="chart-legend" role="group" aria-label="预测周期图例">{curves.map(curve => <button type="button" className="secondary" key={curve.id}
      aria-pressed={!hidden.includes(curve.id)} onClick={() => setHidden(current => current.includes(curve.id) ?
        current.filter(id => id !== curve.id) : [...current, curve.id])}>
      <svg aria-hidden="true" className="chart-key" width="24" height="12" viewBox="0 0 24 12">
        <line x1="2" x2="22" y1="6" y2="6" stroke={curve.color} strokeWidth="3" strokeDasharray={curve.dash}/>
      </svg>{curve.label}</button>)}</div>
    <TimeChart curves={curves.filter(curve => !hidden.includes(curve.id))} label="多周期累计 Pearson IC"/>
    <figcaption className="subtitle">横轴为信号日期。每条曲线累加该预测周期有效日期的 Pearson IC，缺失日期留空。点击图例可切换预测周期。</figcaption>
    </figure>
    <div className="table-wrap"><table><thead><tr><th>周期</th><th>Pearson IC</th><th>Rank IC</th><th>有效期数</th><th>有效样本</th></tr></thead>
      <tbody>{Object.entries(data.periods).map(([id, value]) => {
        const row = value as Row;
        return <tr key={id}><td>{id} bar{Number(id) === horizon ? ' · 主周期' : ''}{!row.compatible ? ' · 调仓不兼容' : ''}</td>
          <td>{row.ic == null ? '未定义' : fmt.format(row.ic)}</td><td>{row.rank_ic == null ? '未定义' : fmt.format(row.rank_ic)}</td>
          <td>{row.valid_periods}/{row.eligible_periods}</td><td>{row.valid_samples}</td></tr>;
      })}</tbody></table></div>
  </section>;
}

export function ParameterTuning({tuning}: {tuning?: Row}) {
  if (!tuning) return null;
  return <details className="subpanel">
    <summary>{tuning.phase === 'training' ? '训练集' : '验证集'}参数调优 · {tuning.horizon} bar · {tuning.common_periods} 个共同有效日期</summary>
    <p>训练公式 <code>{tuning.baseline_expression}</code></p>
    <p>冻结公式 <code>{tuning.selected_expression}</code></p>
    <p>{tuning.source === 'llm' ? '参数建议来自 LLM，分数由程序计算。' : '参数由程序试算。'}
      {tuning.llm_error && ' LLM 建议未取得：' + tuning.llm_error}</p>
    <div className="table-wrap"><table><thead><tr><th>试算公式</th><th>{tuning.phase === 'training' ? '训练' : '验证'} Pearson IC</th></tr></thead>
      <tbody>{tuning.trials.map((row: Row) => <tr key={row.expression}>
        <td className="mono">{row.expression}{row.expression === tuning.selected_expression && ' · 已选'}</td>
        <td>{row.ic == null ? '有效日期不足' : fmt.format(row.ic)}</td>
      </tr>)}</tbody>
    </table></div>
  </details>;
}

const portfolioModes = [
  {id: 'long_only', label: '纯做多', color: colors[0]},
  {id: 'long_short', label: '多空组合', color: colors[1]},
];
const pendingComparison = ['queued', 'running', 'cancelling'];

export function PortfolioComparison({api, factorId, holdoutId, report, decision}: {
  api: Api; factorId: string; holdoutId?: string; report: Row; decision?: Row;
}) {
  const [state, setState] = useState<Row>({});
  const [error, setError] = useState('');
  const [attempt, setAttempt] = useState(0);
  const route = '/factors/' + factorId + '/portfolio-comparison' +
    (holdoutId ? '?holdout_id=' + encodeURIComponent(holdoutId) : '');
  useEffect(() => {
    let active = true;
    let timer: ReturnType<typeof setTimeout>;
    async function load(initial: boolean) {
      try {
        let value = await api(route);
        if (!active) return;
        if (initial && !value.report && (!value.job || value.job.status === 'completed' ||
          (attempt > 0 && !pendingComparison.includes(value.job.status)))) {
          value = await api(route, 'POST');
        }
        if (!active) return;
        setState(value);
        if (!value.report && pendingComparison.includes(value.job?.status)) {
          timer = setTimeout(() => load(false), 1200);
        }
      } catch (err) {
        if (active) setError((err as Error).message);
      }
    }
    setError('');
    setState({});
    load(true);
    return () => { active = false; clearTimeout(timer); };
  }, [api, route, attempt]);

  const primary = report.config.position_mode || 'long_short';
  const rows = portfolioModes.map(mode => ({...mode, primary: mode.id === primary,
    strategy: mode.id === primary ? report.strategy :
      mode.id === state.report?.position_mode ? state.report.strategy : null,
  }));
  const failure = error || (!state.report && ['failed', 'cancelled', 'interrupted', 'completed'].includes(state.job?.status)
    ? state.job.error || '组合对照未完成' : '');
  const metrics = [
    {label: '年化收益', key: 'returns', percent: true}, {label: 'Sharpe', key: 'sharpe'},
    {label: 'Calmar', key: 'calmar'}, {label: '最大回撤', key: 'max_dd', percent: true},
    {label: '回撤恢复 · bar', key: 'max_dd_recovery'}, {label: '胜率', key: 'winning_rate', percent: true},
    {label: '日均换手', key: 'turnover', percent: true}, {label: 'Fitness', key: 'fitness'},
    {label: '已完成交易数', key: 'completed_trades'},
  ];
  const admission = report.purpose === 'admission_test' || report.purpose === 'selection_test';
  const verdict = admission ? decision : undefined;
  return <>
    {rows.map(row => row.strategy ?
      <StrategyPnl key={row.id} strategy={row.strategy} currency={report.config.currency} portfolio={row.label} color={row.color}/> :
      <section className="card" key={row.id}>
        <h2>策略累计 PnL · {report.config.currency} · {row.label}</h2>
        {failure ? <div className="actions"><p role="alert">{failure}</p>
          <button type="button" className="secondary" onClick={() => setAttempt(value => value + 1)}>重试 {row.label}回测</button></div> :
          <p role="status">{state.job?.status === 'queued' ? '回测已排队' : '正在准备回测'}</p>}
      </section>)}
    <section className="card" aria-label={verdict ? '测试准入裁决' : '组合回测指标'}>
      <h3>{verdict ? '测试准入裁决' + (verdict.rule_version ? ' · 规则 ' + verdict.rule_version : '') : '组合回测指标'}</h3>
      <p className="subtitle">{report.config.test_start} 至 {report.config.test_end} ·
        {' '}{report.config.cost_mode === 'net' ? '扣费净收益' : '毛收益'} · Pearson IC {report.ic == null ? '未定义' : fmt.format(report.ic)}</p>
      <div className="table-wrap"><table aria-label="纯做多与多空回测指标">
        <thead><tr><th scope="col">指标</th>{rows.map(row => <th scope="col" key={row.id}>
          {row.label}{row.primary && (admission ? ' · 准入组合' : ' · 任务组合')}
        </th>)}</tr></thead>
        <tbody>{metrics.map(metric => <tr key={metric.key}><th scope="row">{metric.label}</th>
          {rows.map(row => {
            const value = row.strategy?.[metric.key];
            return <td key={row.id}>{value == null ? '—' :
              fmt.format(value * (metric.percent ? 100 : 1)) + (metric.percent ? '%' : '')}</td>;
          })}
        </tr>)}</tbody>
      </table></div>
      {verdict && <AdmissionChecks decision={verdict}/>}
    </section>
  </>;
}

export function IndependentTest({api, factorId, expression, purpose}: {
  api: Api; factorId: string; expression: string; purpose?: 'report_only' | 'backfill';
}) {
  const [state, setState] = useState<Row>({});
  const [error, setError] = useState('');
  const [starting, setStarting] = useState(false);
  const route = '/factors/' + factorId + '/holdout' + (purpose ? '?purpose=' + purpose : '');
  const pending = ['queued', 'running', 'cancelling'].includes(state.job?.status);
  useEffect(() => {
    let active = true;
    setStarting(true);
    api(route).then(async value => {
      if (!active) return;
      if (value.report || value.job || purpose) {
        setState(value);
        return;
      }
      const requested = await api(route, 'POST');
      const result = requested.report ? await api(route) : {job: requested};
      if (active) setState(result);
    }).catch(err => {if (active) setError(err.message);})
      .finally(() => {if (active) setStarting(false);});
    return () => {active = false;};
  }, [route]);
  useEffect(() => {
    if (!pending) return;
    let active = true;
    const timer = window.setInterval(() => {
      api(route).then(value => {if (active) {setState(value); setError('');}})
        .catch(err => {if (active) setError(err.message);});
    }, 1000);
    return () => {active = false; window.clearInterval(timer);};
  }, [route, pending]);
  const saved = state.report;
  const result = saved?.report;
  return <section className="card">
    <h2>{purpose === 'report_only' ? '独立保留报告' : purpose === 'backfill' ? '历史因子可比测试补评' : '测试集因子表现'}</h2>
    {!saved && (pending || starting) && <p role="status">{state.job?.status === 'queued' ? '测试报告已排队' : '正在生成测试报告'}</p>}
    {!saved && !starting && !pending && <button type="button" className="secondary" onClick={async () => {
      setStarting(true); setError('');
      try {
        const value = await api(route, 'POST');
        setState(value.report ? await api(route) : {job: value});
      } catch (err) {setError((err as Error).message);}
      finally {setStarting(false);}
    }}>{purpose === 'report_only' ? '运行独立保留评估' : purpose === 'backfill' ? '生成可比测试证据' : '重试测试评估'}</button>}
    {(error || state.job?.error) && <p role="alert">{error || state.job.error}</p>}
    {saved && <>
      <p className="subtitle">{({selection:'测试集 · 准入筛选', independent:'独立评估', retest:'复测 · 区间已使用', previously_exposed:'复测 · 区间已有训练或筛选记录', unverified:'独立性未核实'} as Row)[saved.independence]}</p>
      <p className="subtitle">测试区间 {result.config.test_start} 至 {result.config.test_end}</p>
      <p className="mono">{expression}</p>
      {purpose &&
      <dl className="metrics test-metrics">
        {[
          ['Pearson IC', result.ic], ['Sharpe', result.strategy.sharpe], ['Fitness', result.strategy.fitness],
          ['年化收益', result.strategy.returns, true], ['最大回撤', result.strategy.max_dd, true],
          ['回撤恢复 · bar', result.strategy.max_dd_recovery], ['Calmar', result.strategy.calmar],
          ['胜率', result.strategy.winning_rate, true], ['日均换手', result.strategy.turnover, true],
        ].map(([name, value, percentage]) => <div className="metric" key={name}>
          <dt>{name}</dt><dd>{value == null ? '未定义' : percentage ? fmt.format(Number(value) * 100) + '%' : fmt.format(Number(value))}</dd>
        </div>)}
      </dl>}
      <FinancialEvidence api={api} factorId={factorId} report={saved.report}/>
      {!purpose && <details><summary>测试集 IC 衰减 · 仅诊断</summary><FactorDecay api={api} factorId={factorId} data={result.ic_decay}/></details>}
      {result.adjusted_ic!=null&&<p>原始 IC {result.ic?.toFixed(4)} · 方向校正 IC {result.adjusted_ic.toFixed(4)}</p>}
      <HorizonChart report={saved.report} horizon={saved.report.config.horizon}/>
      {!purpose ? <PortfolioComparison key={'portfolios-' + saved.id} api={api} factorId={factorId} holdoutId={saved.id}
        report={result} decision={state.decision}/> :
        <StrategyPnl strategy={result.strategy} currency={result.config.currency}/>}
      {purpose !== 'backfill' && <GroupNetValue key={'groups-' + saved.id} api={api} factorId={factorId} holdoutId={saved.id}/>}
    </>}
  </section>;
}
