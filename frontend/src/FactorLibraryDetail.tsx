import {useEffect, useState} from 'react';
import {engineNames, factorName} from './ResearchNames';
import './factor-library.css';

type Row = Record<string, any>;
export function FactorDetails({factor, dataset, task, openTask}: {
  factor: Row; dataset?: string; task?: string; openTask?: () => void;
}) {
  const config = factor.report?.config || {};
  const industry = factor.source_plan?.auxiliary_sources?.find((source: Row) => source.industry_mode);
  const items = [
    ['研究来源', engineNames[factor.engine] || factor.engine],
    ['行情数据', dataset],
    ['研究模式', factor.mode === 'time_series' ? '时序择时' : '截面选股'],
    ['信号方向', config.direction === -1 ? '反向使用' : config.direction === 1 ? '正向使用' : null],
    ['预测周期', config.horizon != null ? `${config.horizon} bar` : null],
    ['调仓周期', config.rebalance_interval != null ? `${config.rebalance_interval} bar` : null],
    ['输入字段', (factor.formula_display?.fields || []).map((field: Row) => field.label).join('、') || factor.fields?.join('、')],
    ['行业分类版本', industry && [industry.name || '行业数据', ...(industry.taxonomies || []), industry.version.slice(0, 8)].join(' · ')],
    ['行业研究用途', industry && (factor.exploratory_industry ? '历史快照探索 · 不参与正式准入' : '已验证可用时点')],
  ];
  return <section className="card factor-overview">
    <p className="factor-kicker">因子基本信息</p>
    <h2>{factorName(factor)}</h2>
    {task && <p>{openTask ? <button className="ghost" type="button" onClick={openTask}>{task} ↗</button> : task}</p>}
    <dl className="detail-grid factor-profile">{items.filter(([, value]) => value != null).map(([name, value]) =>
      <div key={name}><dt>{name}</dt><dd>{value}</dd></div>)}</dl>
    <details><summary>记录标识与数据版本</summary>
      <dl className="detail-grid factor-profile">
        <div><dt>因子 ID</dt><dd>{factor.id}</dd></div>
        <div><dt>任务 ID</dt><dd>{factor.task_id}</dd></div>
        <div><dt>数据集 ID</dt><dd>{factor.dataset_id}</dd></div>
        <div><dt>数据版本</dt><dd>{factor.dataset_version}</dd></div>
      </dl>
    </details>
  </section>;
}

export function FactorCorrelations({factors, selected, onSelect, load, openFactor}: {
  factors: Row[]; selected: string; onSelect: (id: string) => void;
  load: Loader; openFactor: (id: string) => void;
}) {
  return <section className="card correlation-card">
    <h2>入库因子相关性</h2>
    <Comparison key={factors.map(f=>f.id).join(',')} load={load} selected={selected}
      onSelect={onSelect} openFactor={openFactor}/>
  </section>
}

type Loader = (path:string, signal:AbortSignal)=>Promise<Row>;
const size = 16;
const width = 96, height = 42;

function useQuery(path:string, load:Loader, refresh:()=>void){
  const [data,set] = useState<Row>();
  useEffect(()=>{
    if(!path)return;
    const ctrl=new AbortController();
    const timer=setTimeout(()=>load(path,ctrl.signal).then(value=>{
      if(!ctrl.signal.aborted)set({path,...value});
    }).catch(e=>{
      if(ctrl.signal.aborted)return;
      if(e.message==='快照已更新')refresh();
      else set({path,error:e.message});
    }),60);
    return ()=>{clearTimeout(timer);ctrl.abort()};
  },[path,load]);
  return data?.path===path?data:undefined;
}

export function Comparison({load,selected,onSelect,openFactor}:{
  load:Loader; selected?:string; onSelect?:(id:string)=>void; openFactor?:(id:string)=>void
}){
  const ops=!onSelect;
  const [revision,setRevision]=useState(0);
  const refresh=()=>setRevision(v=>v+1);
  const base='/similarity/'+(ops?'operators':'factors')+'?revision='+revision;
  const index=useQuery(base,load,refresh);
  const items:Row[]=index?.items||[];
  const n=items.length;
  const [offset,setOffset]=useState([0,0]);
  const [query,setQuery]=useState('');
  const [row,col]=offset.map(v=>Math.max(0,Math.min(v,n-size)));
  const url=n?base+'&snapshot='+index?.snapshot:'';
  const tile=useQuery(url && url+'&row='+row+'&col='+col+'&size='+size, load,refresh);
  const anchor=items.find(f=>f.id===selected);
  const line=useQuery(anchor?url+'&anchor='+encodeURIComponent(anchor.id):'',load,refresh);
  const name=(f:Row)=>ops?f.name+' v'+f.version:factorName(f);
  const signature=(f:Row)=>f.signatures?.map((p:string[])=>f.name+'('+p.join(', ')+')').join(' / ')||'缺少签名';
  const detail=(f:Row)=>name(f)+' · '+f.id+' · '+(ops?signature(f):f.pool||'缺证');
  const cross=(a:Row,b:Row)=>!ops && a.pool && b.pool && (a.pool!==b.pool||a.purpose!==b.purpose);
  const status=(a:Row,b:Row,v:number|null)=>cross(a,b)?'跨池不可比':v==null?(ops?'缺少签名':'不可用'):'同池';
  const ranked=anchor && line?.matrix?items.map((f,i)=>({f,v:line.matrix[0][i] as number|null}))
    .filter(({f})=>f.id!==anchor.id).sort((a,b)=>
      Number(!!cross(anchor,a.f))-Number(!!cross(anchor,b.f)) ||
      (b.v??-1)-(a.v??-1)||a.f.id.localeCompare(b.f.id)):[];
  const error=index?.error||tile?.error||line?.error;
  if(error)return <p role="alert">{error} <button onClick={refresh}>重试</button></p>;
  if(!index)return <p>读取清单中…</p>;
  if(!n)return <p>{ops?'暂无算子':'暂无入库因子'}</p>;
  const visible=items.slice(col,col+size);
  return <div className="sim-view">
    <p>{n} × {n} · {ops?'标准调用 AST · 子树 Dice，比较参数位置、类型和算子名。分数不代表定义树、经济含义或收益相关性。':'因子值 |Spearman| · 同池比较，跨池不可比，缺证不可用。'}</p>
    <div className="correlation-legend">0 · 弱<i/>1 · 强 <button className="secondary" onClick={refresh}>刷新矩阵</button></div>
    {!ops&&<div className="sim-controls">
      <input aria-label="检索主因子" placeholder="按名称或标识检索" value={query} onChange={e=>setQuery(e.target.value)}/>
      <label>主因子 <select aria-label="基准因子" value={anchor?.id||''} onChange={e=>onSelect?.(e.target.value)}>
        <option value="">选择后查看相关性长表</option>
        {items.filter(f=>f===anchor||detail(f).toLowerCase().includes(query.trim().toLowerCase())).map(f=>
          <option key={f.id} value={f.id}>{name(f)} · {f.id}</option>)}
      </select></label></div>}
    <div className="sim-scroll" tabIndex={0} onScroll={e=>{
      const el=e.currentTarget;
      const next=[Math.floor(el.scrollTop/height),Math.floor(el.scrollLeft/width)];
      if(next.some((v,i)=>v!==offset[i]))setOffset(next);
    }}>
      <div style={{height:n*height+height,width:n*width+190}}>
        <table className="sim-grid" aria-label={ops?'算子调用 AST 相似度热力图':'全库因子相关性热力图'}
          style={{position:'relative',top:row*height,left:col*width,width:190+visible.length*width}}>
          <thead><tr><th style={{width:190}}>行 / 列</th>{visible.map((f,j)=>
            <th key={f.id} title={detail(f)}>{col+j+1} · {name(f)}</th>)}</tr></thead>
          <tbody>{items.slice(row,row+size).map((f,i)=><tr key={f.id}>
            <th title={detail(f)}>{row+i+1} · {ops?name(f):<button aria-current={anchor===f} onClick={()=>openFactor?.(f.id)}>{name(f)}</button>}</th>
            {visible.map((g,j)=>{
              const v=tile?.matrix[i][j];
              const label=!tile?'…':v==null?status(f,g,v):v.toFixed(2);
              return <td key={g.id} title={detail(f)+' × '+detail(g)+' · '+label}
                style={{background:v==null?'repeating-linear-gradient(135deg,#eef1f4,#eef1f4 4px,#e5e9ed 4px,#e5e9ed 6px)': 'hsl(174 55% '+(97-72*v)+'%)',color:v>.62?'white':'#102936'}}>{label}</td>
            })}
          </tr>)}</tbody>
        </table>
      </div>
    </div>
    {ops&&<details><summary>全部版本与调用签名</summary>{items.map(f=><p key={f.id}>{detail(f)}</p>)}</details>}
    {anchor&&<><h3>{name(anchor)} · 绝对相关性降序</h3>
      {!line?<p>加载中…</p>:n===1?<p>暂无其他入库因子</p>:<div className="sim-list"><table aria-label="主因子相关性长表">
        <thead><tr>{['因子','标识','证据池','|ρ|','状态'].map(x=><th key={x}>{x}</th>)}</tr></thead>
        <tbody>{ranked.map(({f,v})=><tr key={f.id}><td><button onClick={()=>openFactor?.(f.id)}>{name(f)}</button></td>
          <td>{f.id}</td><td>{f.pool||'—'}</td><td>{v==null?'—':v.toFixed(4)}</td><td>{status(anchor,f,v)}</td></tr>)}</tbody>
      </table></div>}</>}
  </div>
}
