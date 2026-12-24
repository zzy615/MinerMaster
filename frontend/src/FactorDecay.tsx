import {useEffect, useState} from 'react';

type Point = {lag: number; ic: number | null; periods: number; samples: number};
type Decay = {delay: number; points: Point[]};
type Props = {
  data?: Decay;
  factorId: string;
  api: (path: string, method?: string) => Promise<any>;
};

export function FactorDecay({data, factorId, api}: Props) {
  const [loaded, setLoaded] = useState<Decay>();
  const [pending, setPending] = useState(false);
  const [error, setError] = useState('');
  const [cursor, setCursor] = useState(0);
  const route = '/factors/' + factorId + '/ic-decay';
  useEffect(() => {
    if (!pending || data) return;
    let active = true;
    let timer: number | undefined;
    async function load(method: string) {
      try {
        const result = await api(route, method);
        if (!active) return;
        if (result.data) {
          setLoaded(result.data);
          setPending(false);
        } else if (['queued', 'running'].includes(result.job?.status)) {
          timer = window.setTimeout(() => load('GET'), 1500);
        } else throw new Error(result.job?.error || '当前报告缺少可重放的测试数据');
      } catch (e) {
        if (active) {
          setPending(false);
          setError((e as Error).message);
        }
      }
    }
    load('POST');
    return () => {active = false; window.clearTimeout(timer);};
  }, [pending, data, route, api]);
  const decay = data || loaded;
  if (!decay) return <div>
    <button type="button" className="secondary" disabled={pending}
      onClick={() => {setError(''); setPending(true);}}>
      {pending ? '正在回放冻结测试…' : '补算测试集因子衰减'}
    </button>
    {error && <p role="alert">{error}</p>}
  </div>;
  const {points, delay} = decay;
  const range = Math.max(...points.map(p => Math.abs(p.ic ?? 0)), .001);
  const selected = points[cursor] || points[0];
  const step = 700 / points.length;
  const format = (n: number | null) => n == null ? '样本不足' : n.toFixed(4);
  return <figure className="ic-figure">
    <h3>因子衰减 · 测试集单期 Pearson IC</h3>
    <p className="subtitle">信号后延迟 {delay} bar 入场。横轴为入场后的第 k 根 bar，纵轴保留 IC 正负号。</p>
    {points.some(p => p.ic != null) ? <>
      <svg viewBox="0 0 790 212" width="100%" role="img" aria-label="测试集因子衰减">
        {[-1, -.5, 0, .5, 1].map(t => <g key={t}>
          <line x1="68" x2="768" y1={96-80*t} y2={96-80*t} stroke={t ? '#d5dfe5' : '#688494'}/>
          <text x="59" y={100-80*t} textAnchor="end" fontSize="12" fill="currentColor">{(range*t).toFixed(4)}</text>
        </g>)}
        {points.map((p,i) => {
          const x = 68 + i*step;
          const height = (p.ic ?? 0) / range * 80;
          return <g key={p.lag} tabIndex={0} onFocus={() => setCursor(i)} onMouseEnter={() => setCursor(i)}
            onClick={() => setCursor(i)} aria-label={'第 ' + p.lag + ' 期 IC ' + format(p.ic)}>
            <rect x={x} y="10" width={step} height="172" fill={i === cursor ? '#759aa822' : 'transparent'}/>
            {p.ic == null ? <text x={x+step/2} y="100" textAnchor="middle" fill="#718096">×</text> :
              <rect x={x+step*.17} width={step*.66} y={96-Math.max(height,0)} height={Math.max(1,Math.abs(height))}
                fill={height >= 0 ? '#168364' : '#b36026'}/>}
            <text x={x+step/2} y="201" textAnchor="middle" fill="currentColor" fontSize="13">{p.lag}</text>
          </g>;
        })}
      </svg>
      <figcaption>第 {selected.lag} 期 · IC {format(selected.ic)} · 有效期数 {selected.periods} · 配对样本 {selected.samples}
        {' · '}× 表示样本不足</figcaption>
    </> : <p>该测试区间没有可计算的单期 IC。</p>}
  </figure>;
}
