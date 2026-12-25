type Row = Record<string, any>;
const fmt = (v?: number) => v?.toFixed(4) ?? '—';
const sign = (v?: number) => v ? v > 0 ? '正向' : '负向' : '未提供';

export function TrainingChoice({data:e, unit='交易日'}:{data?:Row,unit?:string}) {
  if (!e?.points?.length) return <p>未保存训练选期证据</p>;
  const points: Row[] = e.points;
  const scale = Math.max(.001,...points.flatMap(p=>[Math.abs(p.holding??0),Math.abs(p.marginal??0)]));
  const x = (i:number)=>points.length===1?320:65+i*545/(points.length-1);
  const y = (ic:number)=>105-88*ic/scale;
  const index = points.findIndex(p=>p.h===e.h);
  return <section className="subpanel">
    <h3>训练集 Pearson IC 衰减 · {points.length} 个周期</h3>
    <p>模型预期 {sign(e.expected)} · 训练推断 {sign(e.inferred)} · {e.locked_direction?'手动锁定':'执行'} {sign(e.direction)} {e.conflict&&<strong> · 假设冲突</strong>} {e.override&&' · 人工覆盖训练方向'}</p>
    <p>{e.reason||e.source} {e.h&&<strong> · H = {e.h} {unit}</strong>} {e.h&&unit==='交易日'&&' · 每 '+e.interval+' 日更新'+(e.schedule==='staggered'?'一批':'整仓')} {e.warning}</p>
    <p>蓝色 · 边际 IC　橙色 · 累计持有期 IC　虚线 · 冻结点</p>
    <svg viewBox="0 0 640 230" width="100%" role="img" aria-label="训练边际和累计持有期 IC">
      {[scale,0,-scale].map(v=><g key={v}><text x="0" y={y(v)+4} fill="currentColor" fontSize="12">{fmt(v)}</text><path stroke="currentColor" opacity=".2" d={`M65 ${y(v)}h545`}/></g>)}
      {index>=0&&<path stroke="currentColor" strokeDasharray="4 3" d={`M${x(index)} 8v192`}/>}
      {points.map((p,i)=><g key={p.h}>
        {(i%Math.ceil(points.length/10)===0||i===index)&&<text x={x(i)} y="220" textAnchor="middle" fill="currentColor">{p.h}</text>}
        {['marginal','holding'].map((k,j)=>p[k]!=null&&<g key={k} stroke={j?'#df8726':'#288de3'} strokeWidth="2">
          {points[i-1]?.[k]!=null&&<line x1={x(i-1)} x2={x(i)} y1={y(points[i-1][k])} y2={y(p[k])}/>}
          <circle cx={x(i)} cy={y(p[k])} r={index===i?4:2}><title>{p.h} {unit} · {fmt(p[k])}</title></circle></g>)}</g>)}
    </svg>
    <p>延迟 {e.delay} bar · 佣金 {e.commission_bps} bp · 滑点 {e.slippage_bps} bp · 相邻标签可能重叠</p>
    {e.ranking.map((r:Row,i:number)=><p key={r.h}>#{i+1}　{r.h} {unit} · 前推净 Sharpe {fmt(r.sharpe)} · 换手 {fmt(r.turnover)} · {r.folds.length} 折</p>)}
    {!!e.folds?.some((f:Row)=>f.net?.length)&&<details><summary>前推各折入围方向与扣费收益</summary>
      {e.folds.map((fold:Row)=><p key={fold.block}>第 {fold.block+1} 段 · {fold.net.map((r:Row)=>r.h+unit+' '+sign(r.direction)+' 日均净收益 '+fmt(r.mean*100)+'%').join(' ／ ')||'无入围周期'}</p>)}
    </details>}
    <details><summary>逐期 IC、有效期数与分段稳定性</summary><div className="table-wrap"><table><thead><tr>{['H','边际 / N','持有 / N','共同 / N','分段 IC','筛选'].map(t=><th key={t}>{t}</th>)}</tr></thead>
    <tbody>{points.map(p=><tr key={p.h}><td>{p.h}</td><td>{fmt(p.marginal)} / {p.marginal_n}</td><td>{fmt(p.holding)} / {p.holding_n}</td><td>{fmt(p.common)} / {p.n}</td><td>{p.blocks.map((b:Row)=>fmt(b.ic)).join(' · ')}</td><td>{p.excluded||(p.stable?'稳定':'未通过')}</td></tr>)}</tbody></table></div></details>
  </section>
}
