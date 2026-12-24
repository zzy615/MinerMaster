import {useEffect,useState} from 'react';

type Row=Record<string,any>;
const fmt=(v?:number)=>v==null?'—':v.toFixed(4);
const names:Record<string,string>={ic:'预测能力',icir:'ICIR',stability:'稳定性',novelty:'独立性',economic:'字段解释',turnover:'换手效率',coverage:'覆盖率'};
const cohort=(r:Row)=>JSON.stringify([r.dataset,r.version]);

export function Candidates({api,openFactor}:{openFactor:(id:string)=>Promise<void>,api:(path:string)=>Promise<Row[]>}){
 const [rows,setRows]=useState<Row[]>([]),[msg,message]=useState('加载中…');
 const [group,choose]=useState(''),[id,select]=useState(''),[query,search]=useState(''),[tick,reload]=useState(0);
 useEffect(()=>{
   let live=true;
   api('/training-candidates').then(data=>{
     if(live){setRows(data);message(data.length?'':'暂无候选记录。运行两段式 MinerMaster 股票截面任务后，通过训练筛选的因子会显示在这里。')}
   }).catch(e=>{if(live)message(String(e))});
   return ()=>{live=false};
 },[tick,api]);
 const groups=new Map(rows.map(r=>[cohort(r),r]));
 const key=groups.has(group)?group:cohort(rows[0]||{});
 const all=rows.filter(r=>cohort(r)===key);
 const active=all.filter(r=>r.state==='active').sort((a,b)=>b.score-a.score);
 const visible=active.filter(r=>String(r.expression).toLowerCase().includes(query.toLowerCase()));
 const lookup=new Map(all.map(r=>[r.id,r]));
 const selected=lookup.get(id)??visible[0]??all[0];
 const old=all.filter(r=>r.replaced_by);
 const heat=visible.slice(0,40);
 function link(r?:Row){
   return r?<button className="secondary" style={{whiteSpace:'normal',overflowWrap:'anywhere',textAlign:'left'}} onClick={()=>select(r.id)}>{r.expression||'历史公式'} · {r.config.horizon} bar</button>:'记录缺失';
 }
 return <>
 <section className="card">
 <div className="card-head"><h2>候选因子库 · 训练筛选</h2><button className="secondary" onClick={()=>reload(tick+1)}>刷新</button></div>
 <p className="subtitle">|IC| ≥ 0.015　·　绝对 Spearman ≤ 0.7　·　保留冻结测试未通过的训练候选</p>
 {msg&&<p role="status">{msg}</p>}
 {!!rows.length&&<>
 <div className="actions"><select aria-label="候选数据集" value={key} onChange={e=>{choose(e.target.value);select('');search('')}}>
 {[...groups].map(([k,r])=><option key={k} value={k}>{r.dataset_name||r.dataset} · {r.version}</option>)}</select>
 <input placeholder="搜索候选公式" aria-label="搜索候选公式" value={query} onChange={e=>{search(e.target.value);select('')}}/>
 <span>当前 {active.length}　已替换 {old.length}</span></div>
 <div className="table-wrap" style={{maxHeight:360}}><table><thead><tr>{['序号','因子公式','综合评分','训练 IC','方向','训练截止'].map(x=><th key={x}>{x}</th>)}</tr></thead>
 <tbody>{visible.map((r,i)=><tr key={r.id} style={{background:r.id===selected?.id?'#149f9422':''}}><td>{i+1}</td><td>{link(r)}</td><td><b>{fmt(r.score)}</b></td><td>{fmt(r.ic)}</td><td>{r.direction>0?'正向':'反向'}</td><td>{r.end.slice(0,10)}</td></tr>)}</tbody></table></div>
 {!visible.length&&<p>没有匹配的当前候选</p>}</>}
 </section>
 {selected&&(visible.length>0||id)&&<section className="card">
 <div className="card-head"><h2>分段 Pearson IC · {selected.state==='active'?'当前候选':'已替换版本'}</h2><strong>综合评分 {fmt(selected.score)}</strong></div>
 <p style={{overflowWrap:'anywhere'}}>{selected.expression} · {selected.config.horizon} bar · {selected.end.slice(0,10)}</p>
 {selected.expression&&<button className="secondary" onClick={()=>openFactor(selected.id)}>查看因子表现 →</button>}
 <div className="detail-grid">{Object.entries(names).map(([k,n])=><div key={k}><span>{n}</span>{fmt(selected.components[k])}</div>)}</div>
 <div className="table-wrap"><table><thead><tr><th>训练区间</th><th>有效期数</th><th>原始 IC</th><th>负 ← 0 → 正</th></tr></thead><tbody>
 {selected.blocks.map((p:Row)=><tr key={p.start}><td>{p.start.slice(0,10)} 至 {p.end.slice(0,10)}</td><td>{p.n}</td><td>{fmt(p.ic)}</td><td style={{minWidth:160}}><div style={{background:'linear-gradient(90deg,transparent 49.6%,#8495a4 50%,transparent 50.4%)'}}><div style={{height:10,width:Math.min(50,Math.abs(p.ic)*500)+'%',marginLeft:Math.max(0,50+Math.min(0,p.ic)*500)+'%',background:p.ic<0?'#e07854':'#159786'}}/></div></td></tr>)}
 </tbody></table></div></section>}
 {!!heat.length&&<section className="card"><h2>候选相关性热力图</h2>
 <p className="subtitle">序号对应上表 · 训练因子值绝对 Spearman · 颜色越深相关性越高 · — 未记录{visible.length>40?' · 显示前 40 项，可搜索缩小范围':''}</p>
 <div className="table-wrap" style={{maxHeight:480}}><table style={{minWidth:0,width:'auto'}}><thead><tr><th>ρ</th>{heat.map((r,i)=><th key={r.id} title={r.expression}>{i+1}</th>)}</tr></thead><tbody>
 {heat.map((r,i)=><tr key={r.id}><th title={r.expression}>{i+1}</th>{heat.map((s,j)=>{
 const v=i===j?1:r.correlations[s.id]??s.correlations[r.id];
 return <td key={s.id} title={r.expression+' × '+s.expression+' · '+fmt(v)} style={{background:v==null?'transparent':'rgba(0,119,116,'+(.08+.92*v)+')',color:v>.55?'white':undefined}}>{v==null?'—':v.toFixed(2)}</td>
 })}</tr>)}</tbody></table></div></section>}
 {!!rows.length&&<section className="card"><h2>替换历史 · {old.length}</h2>
 {!old.length&&<p>暂无替换记录</p>}
 {old.map(r=>{const next=lookup.get(r.replaced_by),delta=next?.increments?.at(-1);
 return <div className="subpanel" key={r.id}>{link(r)} {fmt(r.score)} → {link(next)} {fmt(next?.score)}
 <p>训练截止 {r.end.slice(0,10)} → {next?.end.slice(0,10)} · |ρ| {fmt(next?.correlations[r.id])} · {next?.replaces?.length>1?'组合增量替换':'综合分替换'}</p>
 {delta&&<p>组合 IC {fmt(delta.before.ic)} → {fmt(delta.after.ic)}　ICIR {fmt(delta.before.icir)} → {fmt(delta.after.icir)}　共同 {delta.dates} 期</p>}</div>})}</section>}
 </>
}
