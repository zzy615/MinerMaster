type Row=Record<string,any>
export const initialL1={minutes:237,stamp:'end',unit:'unknown',windows:['all','open','tail'],methods:['mean','std','last'],base:.8,tilt:.2,formula:''}
export function L1Settings({v,set,daily,volume}:{v:Row,set:(v:Row)=>void,daily:boolean,volume:boolean}){
 function options(k:string,items:Record<string,string>){
   return Object.entries(items).map(([key,label])=><label key={key}><input type="checkbox" checked={v[k].includes(key)}
    onChange={e=>set({...v,[k]:e.target.checked?[...v[k],key]:v[k].filter((t:string)=>t!==key)})}/>{label}</label>)
 }
 return <>
 <label>交易分钟截止<select value={v.minutes} onChange={e=>set({...v,minutes:+e.target.value})}><option value={237}>14:57 · 快照参考价</option><option value={240}>15:00 · 完整时段</option></select></label>
 <label>快照标记<select value={v.stamp} onChange={e=>set({...v,stamp:e.target.value})}><option value="end">分钟结束</option><option value="start">分钟开始</option></select></label>
 <label>固定分钟公式（留空由模型搜索）<input value={v.formula} onChange={e=>set({...v,formula:e.target.value})}/></label>
 {daily?<>
 <fieldset><legend>计算分钟因子后取样</legend>{options('windows',{all:'全天',open:'早盘 30 分钟',tail:'尾盘 30 分钟'})}
 <label>自定义交易分钟区间（左闭右开）<input placeholder="如 60-90" value={v.custom||''} onChange={e=>set({...v,custom:e.target.value})}/></label></fieldset>
 <fieldset><legend>因子聚合方式</legend>{options('methods',{mean:'均值',std:'标准差',last:'末值',...(volume?{weighted:'增量成交量加权'}:{})})}</fieldset>
 </>:<>
 <label>盘口数量单位<select value={v.unit} onChange={e=>set({...v,unit:e.target.value})}><option value="unknown">未确认 · 仅预测诊断</option><option value="shares">股</option><option value="lots">手（100 股）</option></select></label>
 <label>底仓比例<input type="number" step=".05" min="0" max="1" value={v.base} onChange={e=>set({...v,base:+e.target.value})}/></label>
 <label>最大偏离比例<input type="number" step=".05" min="0" max="1" value={v.tilt} onChange={e=>set({...v,tilt:+e.target.value})}/></label>
 <label>期初持仓 JSON（留空等权）<input placeholder='{"000001.SZ":1000}' value={v.positions||''} onChange={e=>set({...v,positions:e.target.value})}/></label>
 <p>按对手一档模拟，限制可卖库存。昨收异常时停止模拟，保留诊断。</p>
 </>}
 </>
}
import {TrainingChoice} from './TrainingChoice';
export function L1Results({task}:{task:Row}){
 return <>{task.intraday?.map((r:Row,i:number)=><section className="card" key={i}>
 <TrainingChoice data={r.training_choice} unit="分钟"/>
 {!r.rejected&&<><h2>分钟预测诊断 · {r.horizon} 分钟 · {r.direction>0?'正向':'反向'}</h2><code>{r.expression}</code>
 {r.test?<><details><summary>测试期 IC 衰减 · 仅诊断</summary><div className="table-wrap"><table><thead><tr>{['分钟','训练 IC','测试 IC','方向校正 IC','Rank IC','ICIR','样本数'].map(k=><th key={k}>{k}</th>)}</tr></thead>
 <tbody>{Object.entries(r.test).map(([k,s]:[string,any])=><tr key={k}><td>{k}</td>{[r.training[k].ic,s.ic,s.adjusted_ic,s.rank,s.icir].map((x,j)=><td key={j}>{x?.toFixed(4)??'—'}</td>)}<td>{s.n}</td></tr>)}</tbody></table></div></details>
 <h3>底仓模拟 · 对手一档限量成交</h3>
 {r.simulation.error?<p role="status">{r.simulation.error}</p>:<>
 <p>净增益 {r.simulation.excess.toFixed(2)} 元 · 日均换手 {(100*r.simulation.turnover).toFixed(2)}% · 最大回撤 {(100*r.simulation.drawdown).toFixed(2)}% · 未完全成交 {r.simulation.rejected} 次</p>
 <p>{Object.entries(r.simulation.reasons||{}).map(([k,v])=>k+String(v)).join(" · ")}</p><details><summary>每日策略 / 静态底仓 / 未恢复股数</summary>{r.simulation.history.map((d:Row)=><p key={d.date}>{d.date} · {d.strategy.toFixed(2)} / {d.base.toFixed(2)} / {d.residual}</p>)}</details></>}
 </>:<p>训练已冻结，等待测试</p>}</>}</section>)}
 {task.l1?.version===2&&task.l1.mode==='factor_daily'&&<section className="card"><h2>分钟因子 → 日频组合</h2>{task.nodes?.filter((n:Row)=>n.l1_choice).map((n:Row)=><p key={n.id}>{n.expression} · {n.l1_choice.window} · {n.l1_choice.method} · 训练评分 {n.score?.toFixed(4)}</p>)}</section>}</>
}
