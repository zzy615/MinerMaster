import {Hypothesis} from './FactorPresentation';
import {Candidates} from './Candidates';
import {DirectionPicker, DirectionSummary, FinancialEvidence, routePayload, type Routes} from './Fundamental';
import {BranchEvents, OperatorExploration} from './ResearchExploration';
import {FactorPresentation, TaskResults} from './FactorPresentation';
import {LocalData} from './LocalData';
import {useEffect,useRef,useState} from 'react';
import {createRoot} from 'react-dom/client';
import './style.css';
import './workspace.css';
import {DataTransforms} from './DataTransforms';
import {datasetName, engineNames, factorName, taskName} from './ResearchNames';

type Row=Record<string,any>;
const statusNames:Row={queued:'排队中',running:'运行中',completed:'已完成',failed:'失败',cancelled:'已取消',cancelling:'取消中',interrupted:'已中断',active:'已入库',rejected:'未通过',superseded:'已替换',candidate:'候选',direction:'研究方向',hypothesis:'研究假设',duplicate:'重复公式'};
const reasons:Row={performance_thresholds:'未达到绩效门槛',accepted:'通过准入',replaced_conflicts:'替换相关旧因子',invalid_ic:'IC 无定义',ic_not_above_mean:'绝对 IC 未超过库均值',ic_below_threshold:'绝对 IC 未达到固定门槛',undefined_correlation:'相关性无定义',invalid_fitness:'Fitness 无定义',fitness_not_above_all_conflicts:'Fitness 未超过全部冲突因子'};
const number=(v:any,pct=false)=>v==null?'未定义':pct?`${(Number(v)*100).toFixed(2)}%`:Number(v).toLocaleString('en-US',{maximumFractionDigits:3});
const rewardFormat=new Intl.NumberFormat('zh-CN',{maximumFractionDigits:5});
async function api(path:string,method='GET',body?:any,signal?:AbortSignal){const response=await fetch('/api'+path,{method,signal,headers:body===undefined?{}:{'Content-Type':'application/json'},body:body===undefined?undefined:JSON.stringify(body)});const result=await response.json();if(!response.ok)throw new Error(typeof result.detail==='string'?result.detail:JSON.stringify(result.detail||result));return result;}
import {AdmissionChecks} from './AdmissionChecks';
import {OperatorCatalog} from './OperatorCatalog';
import {FactorCorrelations, FactorDetails} from './FactorLibraryDetail';

const loadFactorCorrelations = (path: string, signal: AbortSignal) => api(path, 'GET', undefined, signal);
import {GroupNetValue,HorizonChart,IndependentTest,ParameterTuning,PortfolioComparison,StrategyPnl} from './BacktestCharts';
import {defaultProtocol,protocolPayload,ResearchProtocolFields} from './ResearchProtocol';
import {AuxiliarySources,AuxiliarySummary,auxiliaryPayload,type AuxiliarySource} from './AuxiliarySources';

function Badge({value}:{value:string}){return <span className={'badge '+value}>{statusNames[value]||value}</span>}
function Metric({title,value,pct=false}:{title:string,value:any,pct?:boolean}){return <div className="metric"><span>{title}</span><b>{number(value,pct)}</b></div>}
function LineChart({data,color='#249f7b'}:{data:Row[],color?:string}){const[hover,setHover]=useState<number|null>(null);const valid=data.filter(x=>x.value!=null);if(!valid.length)return <div className="empty">暂无有效观测</div>;const vals=valid.map(x=>Number(x.value)),lo=Math.min(...vals),hi=Math.max(...vals),range=hi-lo||1;let connected=false;const path=data.map((p,i)=>{if(p.value==null){connected=false;return ''}const cmd=connected?'L':'M';connected=true;return `${cmd}${40+i/Math.max(1,data.length-1)*490},${175-(p.value-lo)/range*140}`}).join(' ');return <><svg className="chart" viewBox="0 0 550 210" onMouseMove={event=>{const box=event.currentTarget.getBoundingClientRect();setHover(Math.min(data.length-1,Math.max(0,Math.round(((event.clientX-box.left)/box.width*550-40)/490*(data.length-1)))));}} onMouseLeave={()=>setHover(null)}>{[0,1,2,3].map(i=><g key={i}><line x1="40" y1={35+i*47} x2="530" y2={35+i*47} stroke="#e6eeeb" strokeDasharray="3 4"/><text x="3" y={38+i*47} className="chart-label">{number(hi-i*(hi-lo)/3)}</text></g>)}<path d={path} stroke={color} strokeWidth="2" fill="none"/><text x="40" y="200" className="chart-label">{String(data[0].timestamp).slice(0,10)}</text><text x="460" y="200" className="chart-label">{String(data[data.length-1].timestamp).slice(0,10)}</text></svg><div className="chart-note">{hover==null?'移动鼠标查看观测':`${data[hover].timestamp}　${number(data[hover].value)}`}</div></>}

const defaultEvaluation={mode:'cross_sectional',horizon:5,reference_price:'close',execution_price:'close',execution_delay:1,holding_period:5,rebalance_interval:5,schedule:'whole',groups:5,book_size:10000000,capital:10000000,currency:'CNY',timezone:'Asia/Shanghai',cost_mode:'net',commission_bps:5,slippage_bps:3,financing_annual:0,funding_daily:0,position_mode:'long_short',direction:1,ic_window:20,min_samples:3,train_end:'2024-02-01',validation_start:'2024-02-05',validation_end:'2024-03-11',test_start:'2024-03-13',test_end:'2024-04-09',report_start:'',report_end:'',multiplier:1};
function researchDates(book:boolean){
 return {train_end:book?'2025-12-31':'2024-12-31',test_start:book?'2026-01-01':'2025-01-01',test_end:'2026-10-19'};
}
function App(){
 const[blocks,setBlocks]=useState(4);
 const[protocol,setProtocol]=useState(defaultProtocol);
 const [routes, setRoutes] = useState<Routes>({});
 const[sources,setSources]=useState<AuxiliarySource[]>([]);
 const[storageDetails,setStorageDetails]=useState<Row>({});
 const[symbolScope,setSymbolScope]=useState(''),[inputStart,setInputStart]=useState('2021-01-01'),[allSymbols,setAllSymbols]=useState(false),[inputPlan,setInputPlan]=useState<Row|null>(null);
 const[preflight,setPreflight]=useState<Row|null>(null);
 const[factorQuery,setFactorQuery]=useState(''),[metadataExtra,setMetadataExtra]=useState(''),[taskAdvanced,setTaskAdvanced]=useState('');
 const[libraryQuery,setLibraryQuery]=useState(''),[anchor,setAnchor]=useState(''),[libraryView,setLibraryView]=useState('factors');
 const[tab,setTab]=useState('tasks'),[datasets,setDatasets]=useState<Row[]>([]),[tasks,setTasks]=useState<Row[]>([]),[factors,setFactors]=useState<Row[]>([]),[status,setStatus]=useState<Row>({}),[engines,setEngines]=useState<Row[]>([]),[error,setError]=useState(''),[busy,setBusy]=useState(false);
 const[datasetId,setDatasetId]=useState(''),[engine,setEngine]=useState('minermaster'),[fields,setFields]=useState<string[]>(['close','volume']),[idea,setIdea]=useState('成交量异常放大后的价格反转'),[evaluation,setEvaluation]=useState<Row>({...defaultEvaluation,...researchDates(false)}),[advanced,setAdvanced]=useState(''),[count,setCount]=useState(4),[budget,setBudget]=useState(300);
 const[selectedTask,setSelectedTask]=useState<Row|null>(null),[selectedFactor,setSelectedFactor]=useState<Row|null>(null),[selectedNode,setSelectedNode]=useState<Row|null>(null),[factorFilter,setFactorFilter]=useState(''),[engineFilter,setEngineFilter]=useState(''),[dataFilter,setDataFilter]=useState('');
 const[uploadId,setUploadId]=useState(''),[preview,setPreview]=useState<Row|null>(null),[mapping,setMapping]=useState<Row>({}),[metadata,setMetadata]=useState<Row>({asset_class:'equity',market:'US',data_type:'bars',frequency:'1d',source:'local',timezone:'UTC'}),[source,setSource]=useState('yahoo'),[symbol,setSymbol]=useState('AAPL'),[start,setStart]=useState('2024-01-01'),[end,setEnd]=useState('2024-02-01');
 const refreshInFlight=useRef<Promise<void>|null>(null);
 const dateSource=useRef('');
 const [candidateView,setCandidateView]=useState(false);
 const factorOrigin=useRef({tab:'performance', scroll:0});
 const refresh=async(full=true,afterCurrent=false)=>{
   if(refreshInFlight.current&&afterCurrent)await refreshInFlight.current.catch(()=>{});
   if(refreshInFlight.current)return refreshInFlight.current;
   const signal=AbortSignal.timeout(15000);
   const load=(path:string,apply:(value:any)=>void)=>api(path,'GET',undefined,signal).then(apply);
   const requests=[load('/tasks?summary=true',setTasks),load('/factors?summary=true',setFactors)];
   if(full)requests.push(load('/datasets',setDatasets),load('/engines',setEngines),load('/status',setStatus));
   const pending=Promise.allSettled(requests).then(results=>{
     const failed=results.find(result=>result.status==='rejected');
     if(failed?.status==='rejected')throw failed.reason;
   });
   refreshInFlight.current=pending;
   try{await pending}finally{refreshInFlight.current=null;}
 };
 useEffect(()=>{
   let closed=false;
   let timer:number|undefined;
   const poll=async(first=false)=>{
     if(first||!document.hidden){
       try{await refresh(first)}catch(e:any){if(first&&!closed)setError(e.message);}
     }
     if(!closed)timer=window.setTimeout(poll,4000);
   };
   void poll(true);
   return()=>{closed=true;window.clearTimeout(timer);};
 },[]);
 useEffect(()=>{if(!datasetId&&datasets.length){const d=datasets.find(d=>d.id===localStorage.getItem('miner-primary'))||datasets.find(d=>d.data_type==='bars')||datasets.find(d=>d.adapter==='l1');if(d)setDatasetId(d.id)}},[datasets,datasetId]);
 const selectedTaskActive=['queued','running','cancelling'].includes(selectedTask?.status);
 useEffect(()=>{
   if(tab!=='tree'||!selectedTask?.id||!selectedTaskActive)return;
   const id=selectedTask.id;
   let closed=false;
   let timer=window.setTimeout(poll,2500);
   async function poll(){
     if(!document.hidden){
       try{
         const value=await api('/tasks/'+id,'GET',undefined,AbortSignal.timeout(15000));
         if(!closed)setSelectedTask(current=>current?.id===id?value:current);
         if(!['queued','running','cancelling'].includes(value.status))return;
       }catch{}
     }
     if(!closed)timer=window.setTimeout(poll,2500);
   }
   return()=>{closed=true;window.clearTimeout(timer);};
 },[tab,selectedTask?.id,selectedTaskActive]);
 const action=async(fn:()=>Promise<any>)=>{setBusy(true);setError('');try{await fn();await refresh(true,true)}catch(e:any){setError(e.message)}finally{setBusy(false)}};
 const change=(key:string,value:any)=>{setEvaluation(old=>({...old,[key]:value}))};
 const showFactor=()=>{if(tab!=='performance'||!selectedFactor){factorOrigin.current={tab,scroll:window.scrollY}};
   setTab('performance');window.scrollTo(0,0)};
 const openFactor=async(id:string)=>{await action(async()=>{setSelectedFactor(await api('/factors/'+id));showFactor()})};
 const returnToFactors=(destination=factorOrigin.current.tab)=>{
   setSelectedFactor(null);setTab(destination);
   requestAnimationFrame(()=>window.scrollTo(0,destination===factorOrigin.current.tab?factorOrigin.current.scroll:0));
 };
 const openTask=async(id:string)=>{if(!id){setSelectedTask(null);setSelectedNode(null);return}
   await action(async()=>{setSelectedTask(await api('/tasks/'+id));setSelectedNode(null);setTab('tree');window.scrollTo(0,0)})};
 const demo=()=>action(async()=>{setProtocol(defaultProtocol);setRoutes({});setEvaluation({...defaultEvaluation,timezone:'UTC'});setInputStart('2024-01-01');setTab('tasks');
   const result=await api('/demo','POST');
   dateSource.current=result.dataset.id;setDatasetId(result.dataset.id)});
 const currentDataset=datasets.find(d=>d.id===datasetId);
 const isBook=currentDataset?.adapter==='l1' && currentDataset.data_type==='orderbook';
 useEffect(()=>{
   if(!currentDataset || dateSource.current===datasetId)return;
   dateSource.current=datasetId;
   setInputStart(isBook?'2025-01-01':'2021-01-01');
   setEvaluation(prev=>({...prev,...researchDates(isBook)}));
 },[datasetId,currentDataset,isBook]);
 const dailyPreset=['last_px','bid_sz_1','ask_sz_1','delta_volume','spread_1','book_imbalance_1'];
 const [fieldQuery,setFieldQuery]=useState('');
 const [dailyThreads,setDailyThreads]=useState('auto');
 const [bookMode,setBookMode]=useState('minute'),[price,setPrice]=useState('');
 const [rules,setRules]=useState<Record<string,string>>({});
 const generation=useRef(0);
 const sourceFields:Row[]=(currentDataset?.fields||[]).filter((f:Row)=>!isBook ||
   (/^(u?int|float|bool)/i.test(f.dtype)));
 const prices=sourceFields.filter(f=>/^(last_px|mid_px|close|vwap_1m|(bid|ask)_px_[1-5])$/.test(f.mapped_to)
    &&(f.mapped_to!=='mid_px'||['bid_px_1','ask_px_1'].every(x=>sourceFields.some(g=>g.mapped_to===x))));
 const invalidate=()=>{
   generation.current++;setInputPlan(null);setPreflight(null);
   sessionStorage.removeItem('minermaster-preflight');
 };
 const switchSource=(id:string)=>{
   invalidate();setFieldQuery("");setDatasetId(id);setSources([]);setRoutes({});setFields([]);
   setSymbolScope('');setAllSymbols(false);setRules({});setPrice('');setBookMode('minute');
   localStorage.setItem('miner-primary',id);
 };
 const usingRoutes = !isBook && engine === 'minermaster' && Object.keys(routes).length > 0;
 const routeOptions = routePayload(routes);
 const directionPeriods = Array.from(new Set(Object.values(routeOptions).flatMap(row => row.horizons)));
 const jobPayload=()=>({dataset_id:datasetId,dataset_version:currentDataset?.version,engine,
   ...(isBook?{l1:{mode:bookMode,...(bookMode==='daily'?{parallelism:dailyThreads}:{}),rules:bookMode==='daily'?Object.fromEntries(Object.entries(rules).filter(([k])=>fields.includes(k)&&k!==price)):{}}}:{}),
   fields:[...fields,...sources.flatMap(source=>Object.values(source.fields))],auxiliary_sources:auxiliaryPayload(sources),
   symbols:symbolScope.trim()?symbolScope.split(',').map(x=>x.trim()).filter(Boolean):null,
   input_start:inputStart||null,all_symbols:allSymbols,evaluation:{...evaluation,
     ...Object.fromEntries(['train_end','test_end'].filter(k=>/^\d{4}-\d{2}-\d{2}$/.test(evaluation[k])).map(k=>[k,evaluation[k]+'T23:59:59.999Z'])),
     ...(advanced?JSON.parse(advanced):{}),
     ...(isBook?{reference_price:price,execution_price:price}:{}),...(!protocol.validation ? {validation_start:'',validation_end:''} : {})},
   ...(usingRoutes ? {fundamental:routeOptions} : {}),
   screen_blocks:blocks,research:{...protocolPayload(protocol),...(usingRoutes ? {horizons: directionPeriods} : {}),tune_parameters:engine==='minermaster'},idea,max_candidates:count,time_budget:budget,max_calls:10,rounds:2,seed:0,
   ...(taskAdvanced?JSON.parse(taskAdvanced):{})});
 const waitInput=async(id:string,epoch=generation.current)=>{
   for(;;){
     const job=await api('/data-jobs/'+id);
     if(epoch!==generation.current)throw new Error('配置已更新，请重新预检');
     if(job.operation!=='input_plan')throw new Error('此作业不是研究预检');
     setPreflight(job);
     if(!['queued','running','cancelling'].includes(job.status))return job;
     await new Promise(resolve=>setTimeout(resolve,1500));
   }
 };
 useEffect(()=>{
   const id=new URLSearchParams(window.location.search).get('preflight')||sessionStorage.getItem('minermaster-preflight');
   if(id&&/^[a-f0-9]{32}$/.test(id))waitInput(id).catch(e=>setError(e.message));
 },[]);
 const checkInput=async(params:Row)=>{const epoch=generation.current;setInputPlan(null);const limits=await api('/local-data/budget');
   const memory=params.memory_mb??(limits.research_default_memory_mb??Math.min(2048,limits.shared_memory_mb));
   if(memory>limits.shared_memory_mb)throw new Error('申请内存超过本机共享额度');
   if(limits.research_default_memory_mb!=null&&memory>limits.research_default_memory_mb)throw new Error('当前可用内存不足以启动预检，请释放系统内存或降低任务额度');
   const queued=await api('/data-jobs','POST',{operation:'input_plan',params:{...params,memory_mb:memory},budget:{
     memory_mb:memory,seconds:params.time_budget,scan_bytes:limits.research_scan_bytes}});
   if(epoch!==generation.current)throw new Error('配置已更新，请重新预检');
   sessionStorage.setItem('minermaster-preflight',queued.id);
   setPreflight(queued);
   const job=await waitInput(queued.id);
   if(job.status!=='completed')throw new Error(job.error||statusNames[job.status]||job.status);
   const result={...job.result,key:JSON.stringify(params)};setInputPlan(result);return result;
 };
 const submit=()=>action(async()=>{
   const params=jobPayload();
   const missingEvidence = sources.some(source => source.industry_mode === 'strict' &&
     datasets.some(d => d.id === source.dataset_id && d.data_type === 'industry' && !d.industry_evidence));
   if(missingEvidence) throw new Error('行业严格模式缺少可用时点证据。请先登记证据、移除该来源或切换历史快照探索。');
   const submittedGeneration=generation.current;
   const needsPlan=isBook || usingRoutes || sources.length || (currentDataset?.manifest_schema_version===2&&currentDataset.scope_required!==false);
   const plan=needsPlan && inputPlan?.key!==JSON.stringify(params) ? await checkInput(params) : inputPlan;
   if(needsPlan){
     if(usingRoutes && !Object.keys(plan?.fundamental?.enabled || {}).length) throw new Error('没有可用的基本面方向，请检查预检提示');
     const blocked=plan?.auxiliary_sources?.find((source:Row)=>source.blocked);
     if(blocked)throw new Error(blocked.industry_mode?'行业分类无可计算分组，请查看数据对齐结果':'财务可用时点覆盖不足，请查看数据对齐结果');
   }
   if(submittedGeneration!==generation.current)throw new Error('主数据配置已变化');
   const task=await api('/tasks','POST',params);setSelectedTask(await api('/tasks/'+task.id));
 });
 const planInput=()=>action(async()=>checkInput(jobPayload()));
 const preflightPending=preflight&&['queued','running','cancelling'].includes(preflight.status);
 const acceptPreview=(value:Row)=>{setPreview(value);const names=value.fields.map((f:Row)=>f.name);const map:Row={};for(const name of names){if(['timestamp','date','datetime','time'].includes(name.toLowerCase())&&!Object.values(map).includes('timestamp'))map[name]='timestamp';if(['symbol','ticker','asset'].includes(name.toLowerCase())&&!Object.values(map).includes('symbol'))map[name]='symbol';}setMapping(map)};
 const upload=async(file:File)=>{await action(async()=>{const response=await fetch('/api/uploads?filename='+encodeURIComponent(file.name),{method:'POST',body:file});const result=await response.json();if(!response.ok)throw new Error(result.detail);setUploadId(result.upload_id);acceptPreview(result);setMetadata(m=>({...m,name:file.name}))})};
 const importing=()=>action(async()=>{const result=await api('/datasets/import','POST',{upload_id:uploadId,metadata:{...metadata,...(metadataExtra?JSON.parse(metadataExtra):{})},mapping});setDatasetId(result.id);setPreview(null);setUploadId('')});
 useEffect(()=>{
   if(!currentDataset)return;
   const available=sourceFields.map((field:Row)=>field.mapped_to).filter((field:string)=>!['timestamp','symbol','available_at','period_end'].includes(field));
   if(isBook){invalidate();setFields([]);setPrice('');setRoutes({});setSources([]);setInputPlan(null);return}
   setFields(old=>{const selected=old.filter(field=>available.includes(field));return selected.length?selected:available.slice(0,1);});
   setInputPlan(null);
   setSources(old=>old.filter(source=>source.dataset_id!==currentDataset.id));
 },[currentDataset?.id]);
 const [dataView,setDataView]=useState('local');
 const dataViews={local:'本地导入',upload:'文件上传',online:'在线获取',derive:'派生工具'};
 const labels:Row={data:'数据获取',tasks:'挖掘任务工作台',library:'因子库',tree:'挖掘过程与结果',performance:'因子表现',operators:'算子库'};
 const datasetById=new Map(datasets.map(dataset=>[dataset.id,dataset]));
 const taskById=new Map(tasks.map(task=>[task.id,task]));
 const lookupDataset=(id:string)=>datasetById.get(id);
 const displayTask=(task:Row)=>taskName(task,lookupDataset(task.dataset_id));
 const activeFactors=factors.filter(f=>f.status==='active');
 const relatedFactorName=(id:string)=>{
   const row=factors.find(f=>f.id===id);
   return row?factorName(row):'查看关联因子';
 };
 const matchingFactors=factors.filter(f=>f.status!=='active'&&[factorName(f),f.id,f.task_id,f.asset_class,f.mode,f.expression,taskById.get(f.task_id)?.idea].join(' ').toLowerCase().includes(factorQuery.toLowerCase())&&(!factorFilter||f.status===factorFilter)&&(!engineFilter||f.engine===engineFilter));
 const factorTable=(rows:Row[])=>rows.length?<div className="table-wrap"><table><thead><tr><th scope="col">因子</th><th>来源 / 模式</th><th>Pearson IC</th><th>Sharpe</th><th>Turnover</th><th>Fitness</th><th>状态</th><th/></tr></thead><tbody>{rows.map(f=>{const metrics=f.freeze_id?f.test_metrics:f.metrics;return <tr key={f.id}><td className="factor-name-cell"><strong>{factorName(f)}</strong><small className="block formula" title={f.expression}>{f.expression}</small></td><td>{engineNames[f.engine]}<small className="block">{f.mode==='time_series'?'时序择时':'截面因子'}</small><small className="block">{f.freeze_id?(metrics?'测试集':'测试待生成'):'历史筛选'}</small></td><td>{metrics?number(metrics.ic):'—'}</td><td>{metrics?number(metrics.sharpe):'—'}</td><td>{metrics?number(metrics.turnover,true):'—'}</td><td>{metrics?number(metrics.fitness):'—'}</td><td><Badge value={f.status}/></td><td><button className="ghost" onClick={()=>openFactor(f.id)}>查看 →</button></td></tr>})}</tbody></table></div>:<p className="empty">当前筛选下还没有因子</p>;
 const taskTable=(rows:Row[])=>rows.length?<div className="table-wrap"><table><thead><tr><th>任务 / 引擎</th><th>研究模式</th><th>进度</th><th>状态</th><th>操作</th></tr></thead><tbody>{rows.map(t=><tr key={t.id}><td><strong className="research-name">{displayTask(t)}</strong><small className="block">{t.id.slice(0,10)}</small></td><td>{t.evaluation?.mode==='time_series'?'时序择时':'截面研究'}</td><td>{t.completed_candidates||0} / {t.max_candidates}</td><td><Badge value={t.status}/>{t.status==="queued"&&t.queue_reason&&<small className="block">{t.queue_reason}</small>}{t.test_progress&&<small className="block">测试待定 {t.test_progress.pending} · 已裁决 {t.test_progress.judged}{t.test_progress.failed>0&&' · 失败 '+t.test_progress.failed}</small>}</td><td><button className="ghost" onClick={()=>openTask(t.id)}>查看过程</button><button className="ghost" onClick={()=>action(async()=>{const result=await api("/tasks/"+t.id+"/rerun","POST");setSelectedTask(await api("/tasks/"+result.id))})}>重跑</button>{['queued','running'].includes(t.status)&&<button className="ghost" onClick={()=>action(()=>api('/tasks/'+t.id+'/cancel','POST'))}>取消</button>}</td></tr>)}</tbody></table></div>:<div className="empty">还没有研究任务。选择数据与引擎，开始一次探索。</div>;
 return <><aside><div className="brand"><b>M</b><span>MinerMaster</span></div><div className="nav-label">研究工作区</div><nav className="nav" aria-label="研究导航">{Object.entries(labels).map(([key,value],i)=><button key={key} className={tab===key?'active':''} aria-current={tab===key?"page":undefined} aria-label={value} onClick={()=>{setSelectedFactor(null);if(key==='tree'){setSelectedTask(null);setSelectedNode(null)}setTab(key);window.scrollTo(0,0)}}><span aria-hidden="true">{['▦','◈','≡','⌘','↗','ƒ'][i]}</span><span className="text">{String(value)}</span></button>)}</nav></aside>
 <div className="shell"><header className="topbar"><div>工作区 / <strong>{labels[tab]}</strong></div><div><span className="connection" data-ready={Boolean(status.llm?.configured)}>{status.llm?.configured?"DeepSeek 已配置":"DeepSeek 未配置"}</span></div></header>{error&&<div className="error" role="alert"><span>{error}</span><button onClick={()=>setError('')}>×</button></div>}
 <div className="pagehead"><div><h1>{labels[tab]}</h1></div><div className="actions"><button className="secondary" disabled={busy} onClick={demo}>创建合成样例</button><button className="secondary" onClick={()=>void refresh(true,true).catch(e=>setError(e.message))}>刷新</button></div></div>
 {tab!=='data'&&<div className="stats">{[['数据集',datasets.length,'已登记版本'],['研究任务',tasks.length,`${tasks.filter(t=>t.status==='running').length} 个运行中`],['候选因子',factors.length,'已生成'],['正式因子',factors.filter(f=>f.status==='active').length,'已入库']].map(([label,value,caption])=><div className="stat" key={label}><div className="stat-label">{label}</div><div className="stat-value">{value}</div><div className="stat-caption">{caption}</div></div>)}</div>}
 {tab==='tasks'&&<><section className="card"><div className="card-head"><h2>配置一次新探索</h2><span className="badge">四种引擎 · 统一评估</span></div><div className="formgrid"><label>研究引擎<select aria-label="研究引擎" value={engine} onChange={e=>{invalidate();setEngine(e.target.value);if(isBook)switchSource(datasets.find(d=>d.data_type==="bars")?.id||"")}}>{engines.map(e=><option key={e.id} value={e.id} disabled={!e.available}>{engineNames[e.id]}{!e.available?'（缺少依赖）':''}</option>)}</select></label><label>主数据集 / 固定版本<select value={datasetId} onChange={e=>switchSource(e.target.value)}><option value="">请选择数据</option>{datasets.filter(d=>!d.financial_profile&&!d.financial_imputation&&(['bars','financials'].includes(d.data_type)||(engine==='minermaster'&&d.adapter==='l1'&&d.book_kind==='snapshot'&&['1min','1m'].includes(d.frequency)))).map(d=><option key={d.id} value={d.id}>{d.adapter==='l1'?'L1 · '+d.frequency+' · ':''}{d.name||`${d.source} · ${d.market} · ${d.frequency}`} / {d.id.slice(0,6)}</option>)}</select></label> {isBook&&<>
   <label>L1 研究模式<select value={bookMode} onChange={e=>{invalidate();setBookMode(e.target.value);setSources([])}}>
    <option value="minute">原始分钟快照</option><option value="daily">日内聚合至日频</option></select></label>
   {bookMode==='daily'&&<label>日频批处理<select value={dailyThreads} onChange={e=>{invalidate();setDailyThreads(e.target.value)}}>
     <option value="auto">自动 · 最多 4 文件 / 2 解码</option><option value="fast">进取 · 最多 6 文件 / 4 解码</option><option value="serial">串行 · 1 线程</option>
   </select><small>{inputPlan ? (inputPlan.read_metrics?.daily_workers ? '预检实际使用 '+inputPlan.read_metrics.daily_workers+' 个文件线程，共享解码线程 '+(inputPlan.read_metrics.arrow_threads||1) : '预检使用常规读取') : '全市场日分区按可用内存调整，其他输入自动回退'}</small></label>}
   {isBook&&bookMode==='daily'&&dailyPreset.every(k=>sourceFields.some(f=>f.mapped_to===k))&&
    <div className="wide"><button type="button" onClick={()=>{
     invalidate();setPrice('last_px');setFields(dailyPreset);setAllSymbols(true);setSymbolScope('');
     setRules({bid_sz_1:'mean',ask_sz_1:'mean',spread_1:'mean',book_imbalance_1:'mean',delta_volume:'sum'});
    }}>应用全市场六字段配置</button> <small>替换主字段与股票范围，按末价、增量成交量合计及四项盘口均值聚合。</small></div>}
   {bookMode==='daily'&&prices.some(f=>f.mapped_to==='last_px')&&<div className="wide">
    <button type="button" onClick={()=>{
      const all=sourceFields.map(f=>f.mapped_to as string);
      invalidate();setSymbolScope('');setAllSymbols(true);setPrice('last_px');setFields(all);
      setRules(Object.fromEntries(all.filter(k=>/^(bid_|ask_)/.test(k)||['spread_1','book_imbalance_1','stale','long_stale','mid_px','vwap_1m'].includes(k)).map(k=>[k,'mean'])));
    }}>全市场全部字段（{sourceFields.length}）</button>
    <small>按股票和交易日计算，布尔均值表示占比。增量默认求和，累计量取末值。公式中的滚动窗口仍按交易日计算。</small></div>}
   <label>标签与执行参考价<select value={price} onChange={e=>{invalidate();setPrice(e.target.value)}}>
     <option value="">请选择源价格列</option>{prices.map(f=><option key={f.name} value={f.mapped_to}>{f.name} → {f.mapped_to}</option>)}</select></label>
   <div className="notice wide">预测与调仓单位为{bookMode==='daily'?'交易日，收盘后可用，价格和累计量取有效末值':'有效分钟快照，午休不计入'}。请核对日期与周期。参考价不保证实际成交。默认排除沪深 B 股、北交所、ST 和当日停牌，按当日代码匹配。
   {inputPlan?.stock_universe&&<p>股票池记录 · 合格 {inputPlan.stock_universe.eligible} · ST {inputPlan.stock_universe.st} · 停牌 {inputPlan.stock_universe.suspended} · 状态缺失 {inputPlan.stock_universe.missing_status} · 别名匹配 {inputPlan.stock_universe.mapped_alias}</p>}
   {!prices.length&&'缺少可用价格，请重新映射 last_px 或其他价格列。'}
   {bookMode==='daily'&&fields.filter(k=>k!==price&&!k.startsWith('cum_')).map(k=><label key={k}>{k}
     <select value={rules[k]||(k.startsWith('delta_')?'sum':'last')} onChange={e=>{invalidate();setRules({...rules,[k]:e.target.value})}}>
     <option value="last">有效末值</option><option value="mean">ts_mean · 均值</option><option value="max">ts_max · 最大</option><option value="min">ts_min · 最小</option>
     {k.startsWith('delta_')&&<option value="sum">ts_sum · 增量求和</option>}</select></label>)}</div>
   </>}<AuxiliarySources datasets={datasets} primary={datasetId} sources={sources} onChange={next=>{setSources(next);setInputPlan(null)}}/><AuxiliarySummary plan={inputPlan}/>
 {!isBook&&engine==='minermaster' && <DirectionPicker routes={routes} plan={inputPlan} change={next=>{setRoutes(next);setInputPlan(null)}}/>}
 <label>研究模式<select value={evaluation.mode} onChange={e=>change('mode',e.target.value)}><option value="cross_sectional">截面因子</option><option value="time_series">时间序列择时</option></select></label>{engine==='minermaster'&&<label className="wide">基本研究想法<small className="block">输入一句市场观察，模型将按观察、理论、预测依据、量化方案和公式展开各分支。</small><textarea placeholder="例如，盈利改善后股价反应较慢的公司，随后一个月可能跑赢同行。" value={idea} onChange={e=>setIdea(e.target.value)}/></label>}<label className="wide">标的范围 · 逗号分隔，空为全部<input value={symbolScope} onChange={e=>setSymbolScope(e.target.value)} placeholder="例如 AAPL, MSFT"/></label><label>研究起点（UTC）<input value={inputStart} onChange={e=>{setInputStart(e.target.value)}} placeholder="2025-01-01"/></label><label>标的范围确认<select value={allSymbols?'all':'selected'} onChange={e=>setAllSymbols(e.target.value==='all')}><option value="selected">使用填写的标的</option><option value="all">明确选择全部标的</option></select></label><div className="wide"><button type="button" className="secondary" disabled={busy||preflightPending||!datasetId||(isBook&&(!price||!fields.length))} onClick={planInput}>预检输入预算</button>{inputPlan&&<p>预计 {number(inputPlan.estimated_bytes/1048576)} MiB · {inputPlan.rows} 行 · {inputPlan.symbols.length} 个标的 · {inputPlan.start} 至 {inputPlan.end} · {inputPlan.input_cache_hit?'命中缓存':'冷读'} · {number(inputPlan.read_metrics?.seconds)} 秒{!isBook&&inputPlan.read_metrics?.daily_workers>0&&" · 日线分片线程 "+inputPlan.read_metrics.daily_workers}</p>}{preflight&&<p role="status">预检{statusNames[preflight.status]||preflight.status} · {preflight.id.slice(0,10)}{preflight.progress?.phase && ' · ' + (({market:'日线与交易资格',auxiliary:'辅助数据匹配',financial:'财报覆盖'} as Row)[preflight.progress.phase] || preflight.progress.phase)}{preflight.progress?.scan_bytes!=null&&` · 已扫描 ${number(preflight.progress.scan_bytes/1048576)} MiB`}{preflight.error&&` · ${preflight.error}`}{!inputPlan&&preflight.result&&` · 预计 ${number(preflight.result.estimated_bytes/1048576)} MiB · ${preflight.result.rows} 行`}</p>}{preflightPending&&<button type="button" className="ghost" disabled={preflight.status==='cancelling'} onClick={()=>api('/data-jobs/'+preflight.id+'/cancel','POST').then(setPreflight).catch(e=>setError(e.message))}>取消预检</button>}</div><div className="wide"><span>可用研究字段 · 已选 {fields.length}</span>
 {isBook&&<><input aria-label="搜索 L1 字段" placeholder="搜索字段，例如 bid、spread" value={fieldQuery} onChange={e=>setFieldQuery(e.target.value)}/>
 <button type="button" className="secondary" onClick={()=>{invalidate();setFields([]);setRules({});setFieldQuery('')}}>清空研究字段</button>
 <p>{fields.join(' · ')||'请勾选研究字段'}　{price&& !fields.includes(price)?'另读标签与执行价 '+price:''}</p></>}<div className="fieldchecks">{sourceFields.filter((f:Row)=> (!isBook||String(f.mapped_to).toLowerCase().includes(fieldQuery.trim().toLowerCase()))&&!['timestamp','symbol','available_at','period_end'].includes(f.mapped_to)).map((f:Row)=><label key={f.name}><input type="checkbox" checked={fields.includes(f.mapped_to)} onChange={e=>{invalidate();setFields(old=>e.target.checked?[...old,f.mapped_to]:old.filter(x=>x!==f.mapped_to))}}/>{isBook&&f.name!==f.mapped_to?f.name+" → ":""}{f.mapped_to}</label>)}</div></div>
 {engine==='minermaster'&&!protocol.validation&&<label>股票截面训练分段<select value={blocks} onChange={e=>setBlocks(Number(e.target.value))}><option value={4}>4 段</option><option value={3}>3 段</option></select></label>}<ResearchProtocolFields directionPeriods={usingRoutes ? directionPeriods : undefined} evaluation={evaluation} change={change} protocol={protocol} setProtocol={setProtocol} dataset={currentDataset}/><label>调仓方式<select value={evaluation.schedule} onChange={e=>change('schedule', e.target.value)}><option value="whole">整仓周期调仓</option><option value="staggered">等额错峰子组合</option></select></label><label>收益模式<select aria-label="收益模式" value={evaluation.cost_mode} onChange={e=>change('cost_mode',e.target.value)}><option value="gross">毛收益</option><option value="net">扣除费用</option></select></label><label>仓位方式<select value={evaluation.position_mode} onChange={e=>change('position_mode',e.target.value)}><option value="long_short">多空等额</option><option value="long_only">只多</option></select></label><label>佣金 / bp<input type="number" min="0" value={evaluation.commission_bps} onChange={e=>change('commission_bps',+e.target.value)}/></label><label>滑点 / bp<input type="number" min="0" value={evaluation.slippage_bps} onChange={e=>change('slippage_bps',+e.target.value)}/></label><label>估值币种<input value={evaluation.currency} onChange={e=>change('currency',e.target.value)}/></label><label>候选数量上限<input type="number" min="1" value={count} onChange={e=>setCount(+e.target.value)}/></label><label>任务时间预算 / 秒<input type="number" min="1" value={budget} onChange={e=>setBudget(+e.target.value)}/></label><label>执行延迟 / bar<input type="number" min="1" value={evaluation.execution_delay} onChange={e=>change('execution_delay',+e.target.value)}/></label></div><div className="notice">Pearson IC · 因子绝对 Spearman 相关性 · 5 组 · 持仓 1000 万 · 财务字段缺失保留 · {engine==='minermaster'&&!protocol.validation?'股票截面 · 候选 |IC| ≥ 0.015，ρ ≤ 0.7 · 正式 |IC| ≥ 0.02，ρ ≤ 0.6':'ρ ≤ 0.7'}</div><details><summary>更多评估参数：IC 窗口、分组、参考价、融资费率、验证与保留区间</summary><textarea className="mono" placeholder='JSON 覆盖，例如 {"ic_window": 30, "funding_daily": 0.0001}' value={advanced} onChange={e=>setAdvanced(e.target.value)}/></details><details><summary>更多任务参数：调用预算、轮数、种群、神经训练与调度奖励</summary><textarea className="mono" value={taskAdvanced} onChange={e=>setTaskAdvanced(e.target.value)} placeholder={'{"max_calls": 8, "rounds": 2, "exploration": 1.4, "stall_limit": 3}'}/></details><button disabled={busy||preflightPending||!datasetId||(isBook&&(!price||!fields.length))||(!fields.length && !(usingRoutes && sources.some(source=>Object.keys(source.fields).length)))} onClick={submit}>启动挖掘任务　→</button></section><section className="card"><div className="card-head"><h2>任务记录</h2><small>页面关闭后，后台仍继续执行</small></div>{taskTable(tasks)}</section></>}
 {tab==='data'&&<>
   <nav className="data-tools" aria-label="数据获取方式">
     {Object.entries(dataViews).map(([key,label])=><button type="button" key={key}
       aria-pressed={dataView===key} onClick={()=>setDataView(key)}>{label}</button>)}
   </nav>
   <div hidden={dataView!=='local'}><LocalData api={api} onPublished={(id,financial)=>{if(!financial)setDatasetId(id);void refresh(true,true).catch(e=>setError(e.message))}}/></div>
 </>}
 {tab==='data'&&dataView==='upload'&&<section className="card data-tool-panel"><h2>文件上传</h2><div className="file"><label>选择 CSV / Parquet / Feather<input type="file" accept=".csv,.parquet,.feather" onChange={e=>{if(e.target.files?.[0])upload(e.target.files[0])}}/></label></div><div className="formgrid">{[['asset_class','资产类别'],['data_type','数据类型'],['frequency','频率'],['market','市场'],['timezone','时区']].map(([key,label])=><label key={key}>{label}{key==='asset_class'?<select value={metadata[key]} onChange={e=>setMetadata(m=>({...m,[key]:e.target.value}))}>{['equity','futures','crypto_spot','crypto_derivative'].map(x=><option key={x}>{x}</option>)}</select>:key==='data_type'?<select value={metadata[key]} onChange={e=>setMetadata(m=>({...m,[key]:e.target.value}))}>{['bars','financials','trades','orderbook'].map(x=><option key={x}>{x}</option>)}</select>:<input value={metadata[key]} onChange={e=>setMetadata(m=>({...m,[key]:e.target.value}))}/>}</label>)}</div><details><summary>补充元数据</summary><label>合约或扩展字段 JSON<textarea className="mono" value={metadataExtra} onChange={e=>setMetadataExtra(e.target.value)} placeholder={'例如 {"contract": {"multiplier": 10, "settlement_currency": "USD", "perpetual": true}}'}/></label></details>{preview&&<><h3>字段映射</h3><div className="formgrid">{preview.fields.map((f:Row)=><label key={f.name}>{f.name} · {f.dtype}<input placeholder="保留原名或填写标准字段名" value={mapping[f.name]||''} onChange={e=>setMapping(m=>{const next={...m};if(e.target.value)next[f.name]=e.target.value;else delete next[f.name];return next})}/></label>)}</div><small>必须映射 timestamp 和 symbol；财务数据还需 available_at 与 period_end。</small><p className="mono">{JSON.stringify(preview.sample?.slice(0,2))}</p><button disabled={busy} onClick={importing}>导入并登记版本</button></>}</section>}
 {tab==='data'&&dataView==='online'&&<section className="card data-tool-panel"><h2>在线行情获取</h2><div className="formgrid"><label>数据来源<select value={source} onChange={e=>{setSource(e.target.value);setSymbol(e.target.value==='binance'?'BTCUSDT':'AAPL')}}><option value="yahoo">Yahoo · 股票 / 期货 K 线</option><option value="binance">Binance · 加密现货 K 线</option></select></label><label>标的代码<input value={symbol} onChange={e=>setSymbol(e.target.value)}/></label><label>频率<select value={metadata.frequency} onChange={e=>setMetadata(m=>({...m,frequency:e.target.value}))}>{['1d','1h','1m'].map(x=><option key={x}>{x}</option>)}</select></label><label>开始时间<input value={start} onChange={e=>setStart(e.target.value)}/></label><label>结束时间 · 不含<input value={end} onChange={e=>setEnd(e.target.value)}/></label></div><button disabled={busy} onClick={()=>action(async()=>{const r=await api('/datasets/acquire','POST',{source,symbol,start,end,frequency:metadata.frequency,asset_class:source==='binance'?'crypto_spot':metadata.asset_class,market:source==='binance'?'Binance':metadata.market});setDatasetId(r.id)})}>拉取并存储</button><p className="subtitle">在线来源覆盖 K 线；逐笔与订单簿可通过本地文件导入。</p></section>}
 {tab==='data'&&dataView==='derive'&&<DataTransforms datasets={datasets} busy={busy} onTransform={(id,parameters)=>action(async()=>{const result=await api('/datasets/'+id+'/derive','POST',parameters);setDatasetId(result.id);setTab('tasks')})}/>}
 {tab==='data'&&<section className="card data-catalog"><div className="card-head"><h2>数据目录</h2><input style={{maxWidth:320}} placeholder="筛选资产、市场、类型、频率或来源" aria-label="筛选数据目录" value={dataFilter} onChange={e=>setDataFilter(e.target.value)}/></div><div className="table-wrap"><table><thead><tr><th>数据集</th><th>资产 / 市场</th><th>类型 / 频率</th><th>行数</th><th>字段</th><th>版本</th></tr></thead><tbody>{datasets.filter(d=>JSON.stringify(d).toLowerCase().includes(dataFilter.toLowerCase())).map(d=><tr key={d.id}><td>{d.display_name||d.name||d.source}<small className="block">{d.id.slice(0,10)}</small></td><td>{d.asset_class}<small className="block">{d.market}</small></td><td>{d.data_type} / {d.frequency}</td><td>{number(d.rows)}</td><td>{d.fields.map((f:Row)=>f.mapped_to).join(', ')}</td><td>{d.version.slice(0,8)}{d.storage_mode&&<details><summary>{d.storage_mode==='external'?'外部引用':'托管分片'}</summary><small>{d.path}</small><small className="block">{d.shards?.length||0} 个托管分片</small><button className="ghost" onClick={()=>action(async()=>{const detail=await api('/datasets/'+d.id+'/storage');setStorageDetails(current=>({...current,[d.id]:detail}));})}>查看存储清单</button>{storageDetails[d.id]&&<ul>{storageDetails[d.id].external.map((item:Row)=><li key={item.path}>{item.path} · {item.status==='stat_matches'?'文件元数据吻合':'不可用'}</li>)}{storageDetails[d.id].shards.map((item:Row)=><li key={item.path}>{item.path} · {item.rows} 行</li>)}</ul>}</details>}<button className="ghost" onClick={()=>{setDatasetId(d.id);setTab('tasks')}}>使用 →</button><button className="ghost" disabled={busy} onClick={()=>{
      const label=d.display_name||d.name||d.id.slice(0,10);
      if(!window.confirm('删除数据集「'+label+'」？这会移除工作区登记及其托管分片。本机源文件会保留。'))return;
      void action(async()=>{await api('/datasets/'+d.id,'DELETE');if(datasetId===d.id)setDatasetId('')});
    }}>删除数据集</button></td></tr>)}</tbody></table></div>{!datasets.length&&<p className="catalog-empty">导入或获取的数据集会显示在这里。</p>}</section>}

 {tab==='library'&&<>
   <nav className="data-tools" aria-label="因子库视图">
     <button type="button" aria-pressed={libraryView==='factors'} onClick={()=>setLibraryView('factors')}>已入库因子</button>
     <button type="button" aria-pressed={libraryView==='correlations'} onClick={()=>setLibraryView('correlations')}>入库因子相关性</button>
   </nav>
   {libraryView==='factors'?<section className="card"><div className="card-head"><h2>已入库因子</h2>
     <input className="factor-search" aria-label="搜索入库因子" placeholder="名称、公式或引擎" value={libraryQuery} onChange={e=>setLibraryQuery(e.target.value)}/>
   </div>{factorTable(activeFactors.filter(f=>[factorName(f),f.expression,engineNames[f.engine],f.id].join(' ').toLowerCase().includes(libraryQuery.trim().toLowerCase())))}</section>:
   <FactorCorrelations factors={activeFactors} selected={anchor} onSelect={setAnchor} load={loadFactorCorrelations} openFactor={openFactor}/>}
 </>}
 {tab==='tree'&&<>
 <section className="card">
   <div className="card-head">
     {selectedTask?<button className="secondary" onClick={()=>{void openTask('');window.scrollTo(0,0)}}>← 返回任务列表</button>:<h2>挖掘任务列表</h2>}
     <select aria-label="选择研究任务" style={{maxWidth:420}} value={selectedTask?.id||''} onChange={e=>openTask(e.target.value)}><option value="">选择任务</option>{tasks.map(t=><option key={t.id} value={t.id}>{displayTask(t)}</option>)}</select>
   </div>
   {selectedTask?<h2>{displayTask(selectedTask)}</h2>:taskTable(tasks)}
 </section>
 {selectedTask&&<>{selectedTask?.nodes?.some((n:Row)=>n.screen)&&<section className="card"><h2>训练筛选 · 分段 Pearson IC</h2><div className="table-wrap"><table><thead><tr>{['公式','初筛股票 / 覆盖率','复筛股票 / 同向率','训练分段 IC','方向','综合分','候选状态'].map(t=><th key={t}>{t}</th>)}</tr></thead><tbody>{selectedTask.nodes.filter((n:Row)=>n.screen).map((n:Row)=>{const a=n.screen['500'],b=n.screen['2000'],q=n.training_score;return <tr key={n.id}><td>{n.expression}</td><td>{a.size} / {(100*a.coverage).toFixed(1)}%</td><td>{b?.stability==null?'—':b.size+' / '+(100*b.stability).toFixed(0)+'%'}</td><td>{q?.blocks.map((p:Row)=><div key={p.start}>{p.start.slice(0,10)} 至 {p.end.slice(0,10)}　{p.ic?.toFixed(4)??'—'}（{p.n}）</div>)}</td><td>{q?(q.direction>0?'正向':'反向'):'—'}</td><td>{q?.score.toFixed(4)??'—'}</td><td>{n.screen_error||n.validation_error||({active:'入候选库',filtered:'未通过',superseded:'已替换'} as Row)[n.candidate_state]||'待裁决'}</td></tr>})}</tbody></table></div></section>}{selectedTask&&<DirectionSummary task={selectedTask}/>}{selectedTask&&<TaskResults key={selectedTask.id} api={api} task={selectedTask} progress={tasks.find(t=>t.id===selectedTask.id)?.test_progress} openFactor={openFactor}/>}<section className="card"><div className="card-head"><h2>研究轨迹</h2></div>{selectedTask?<><div className="actions"><Badge value={selectedTask.status}/><small>{selectedTask.error||`${selectedTask.completed_candidates||0} 个候选 · ${selectedTask.llm_calls||0} 次 LLM 调用`}</small></div><p className="subtitle">{selectedTask.refined_hypothesis||selectedTask.idea||'公共引擎候选记录'}</p><AuxiliarySummary plan={selectedTask.input_plan}/>{selectedTask.training_labels&&<p>训练标签 · {Object.entries(selectedTask.training_labels.periods).map(([h,row]:[string,any])=>h+" bar："+row.valid_periods+" 期"+(selectedTask.training_labels.scored_horizons.includes(Number(h))?"":"（样本不足）")).join(" · ")} · 共同有效 {selectedTask.training_labels.common_periods} 期</p>}<ResearchTree nodes={selectedTask.nodes||[]} select={node=>{setSelectedNode(node);if(node.factor_id){if(selectedTask.research)action(async()=>setSelectedFactor(await api('/factors/'+node.factor_id)));else openFactor(node.factor_id)}}}/>{selectedNode&&<div className="subpanel"><Badge value={selectedNode.status}/><Hypothesis data={selectedNode.economic_hypothesis} final={selectedNode.selected_expression}/><p className="mono">{selectedNode.expression||selectedNode.hypothesis}</p><p>{selectedNode.error||selectedNode.reason}</p><small>算子版本：{JSON.stringify(selectedNode.operator_versions||{})}</small>{selectedNode.training_horizon_scores&&<p>训练 |IC| · {Object.entries(selectedNode.training_horizon_scores).map(([h,score])=>h+" bar "+rewardFormat.format(Number(score))).join(" · ")}</p>}{selectedNode.validation_error&&<p>{selectedNode.validation_error}</p>}<ParameterTuning tuning={selectedNode.parameter_tuning}/>{selectedNode.horizon_statistics&&<HorizonChart report={{purpose:selectedTask?.research?.version===5?'training':'validation',horizon_statistics:selectedNode.horizon_statistics}}/>}</div>}</>:<div className="empty">选择一个任务查看研究树和公式迭代</div>}</section>{selectedTask?.research&&selectedFactor?.id===selectedNode?.factor_id&&selectedFactor&&<><button className="secondary" onClick={showFactor}>查看测试集表现</button></>}{selectedTask&&<section className="card"><h2>分支调度与轮次反馈</h2>{selectedTask.schedule?.[0]?.reward_version===4&&<p className="subtitle">分支均分按已评分因子等权计算。未评分尝试仅影响探索次数与停滞状态，用时和 Token 不扣分。UCB 在每次选择前计算。</p>}<BranchEvents events={selectedTask.branch_events||[]} openNode={id=>setSelectedNode(selectedTask.nodes.find((node:Row)=>node.id===id))}/><div className="table-wrap"><table><thead><tr><th scope="col">轮次</th><th scope="col">分支</th><th scope="col">训练评分 / 历史 |IC|</th><th scope="col">{selectedTask.schedule?.[0]?.reward_version===4?'选择前 UCB':'成本扣分'}</th><th scope="col">{selectedTask.schedule?.[0]?.reward_version===4?'更新后分支均分':'净奖励'}</th><th scope="col">本次用时 / Token</th><th scope="col">累计调用 / Token</th><th scope="col">分配状态</th></tr></thead><tbody>{(selectedTask.schedule||[]).map((s:Row)=>{
 const penalty=s.cost_penalty??(s.observed_cost==null?null:s.observed_cost*(selectedTask.reward_cost_weight??.01));
 const modern=s.reward_version===4;
 const quality=s.training_score??s.training_abs_ic??(modern||penalty==null?null:s.reward+penalty);
 const ucb=s.scores?.[s.branch_id];
 return <tr key={s.id}><td>{s.round}</td><td>{s.branch_id}</td><td>{quality==null?'—':rewardFormat.format(quality)}</td><td>{modern?<>{ucb==null?'首次':rewardFormat.format(ucb)}<small className="block">{s.selection_reason}</small></>:penalty==null?'—':rewardFormat.format(penalty)}</td>
 <td>{s.reward==null?'待评分':rewardFormat.format(s.reward)}{modern&&<small className="block">已评分 {s.arms[s.branch_id].scored} 个</small>}{!s.reward_version&&<small className="block">历史口径</small>}</td>
 <td>{s.attempt_seconds==null?'—':number(s.attempt_seconds)+' 秒 / '+number(s.attempt_tokens)}</td><td>{s.calls} / {number(s.tokens)}</td><td>{Object.entries(s.arms).map(([key,v]:[string,any])=>`${key}: ${v.count} 次 / 停滞 ${v.stall}`).join('；')}</td></tr>})}</tbody></table></div>{(selectedTask.rounds||[]).map((r:Row)=><div className="notice" key={r.id}>第 {r.number} 轮 · 记忆 {r.memory_count} 条 · 发布算子 {r.operators.length} 个
   <OperatorExploration round={r} nodes={selectedTask.nodes||[]} openNode={id=>setSelectedNode(selectedTask.nodes.find((node:Row)=>node.id===id))}/>
   {!!r.operator_exploration?.patterns?.length&&<details><summary>本轮检索 · {r.operator_exploration.patterns.length} 类训练经验</summary>
     {r.operator_exploration.patterns.map((p:Row)=><div key={p.expression} className="subpanel">
       <code>{p.expression}</code><p>成功 {p.outcomes.success||0} · 失败 {p.outcomes.failure||0} · 冗余 {p.outcomes.redundant||0} · 待裁决 {p.outcomes.promising||0}</p>
       <p>{p.mechanism}　{p.lesson}</p>
     </div>)}
   </details>}
   {selectedTask.nodes?.some((n:Row)=>n.round===r.number&&n.ast_review?.reason)&&<details><summary>AST 去重记录</summary>
     {selectedTask.nodes.filter((n:Row)=>n.round===r.number&&n.ast_review?.reason).map((n:Row)=><p key={n.id}>{n.reason} · 相似度 {(100*n.ast_review.similarity).toFixed(1)}%<br/><code>{n.expression}</code> ↔ <code>{n.ast_review.matched}</code></p>)}
   </details>}
   {r.operator_memory&&<details><summary>算子积累</summary>
     <div>LLM 引用 {r.operator_memory.referenced.join('、')||'无'}</div>
     <div>训练实际试算 {Object.entries(r.operator_memory.tested).map(([name,count])=>name+' × '+count).join('、')||'无'}</div>
   </details>}
   {r.research_summary&&<details><summary>研究提议摘要</summary>
     {r.research_summary.status==='missing'?<p>未收到有效研究摘要，可查本轮试算。</p>:
       r.research_summary.proposals.map((row:Row,i:number)=><div key={i}>
         <p>经济依据 {String(row.economic_basis||'未提供')}</p><p>假设 {String(row.hypothesis||'未提供')}</p>
         <p>拟试方案 {Array.isArray(row.approaches)?row.approaches.join('、'):String(row.approaches||'未提供')}</p>
         <p>后续方向 {String(row.next_steps||'未提供')}</p>
       </div>)}
   </details>}
   {(selectedTask.experience||[]).some((item:Row)=>item.round_id===r.id)&&<details><summary>挖掘经验</summary>
     <ul>{selectedTask.experience.filter((item:Row)=>item.round_id===r.id).map((item:Row)=><li key={item.id}>
       {item.pattern&&<><strong>{({success:'成功',failure:'失败',redundant:'冗余',promising:'待裁决'} as Row)[item.pattern]} · {item.lesson}</strong>
       <p>{item.mechanism}</p><p>{item.specification}</p></>}
       {item.summary} {item.node_id&&<button className="ghost" onClick={()=>setSelectedNode(selectedTask.nodes.find((node:Row)=>node.id===item.node_id))}>查看试算节点</button>}</li>)}</ul>
   </details>}
   {!r.operator_exploration&&r.operators.length>0&&<ul>{r.operators.map((id:string)=><li className="mono" key={id}>{id}</li>)}</ul>}
   {(r.rejected_operators||[]).length>0&&<details><summary>未通过的算子</summary><ul>{r.rejected_operators.map((row:Row,i:number)=><li key={i}>{row.name||'未命名'} · {row.reason}</li>)}</ul></details>}
 </div>)}{(selectedTask.training||[]).length>0&&<small>神经搜索训练记录：{selectedTask.training.length} 次；最新预测器损失 {number(selectedTask.training[0].predictor_loss)}</small>}</section>}</>}</>}
 {tab==='operators'&&<OperatorCatalog load={()=>api('/operators')} openFactor={openFactor} api={api}/>}
 {tab==='performance'&&<>
   {!selectedFactor&&<nav className="actions" aria-label="因子表现视图">
     <button aria-pressed={!candidateView} className={candidateView?'secondary':'primary'} onClick={()=>setCandidateView(false)}>未入库因子</button>
     <button aria-pressed={candidateView} className={candidateView?'primary':'secondary'} onClick={()=>setCandidateView(true)}>候选因子库</button>
   </nav>}
   {candidateView&&<div hidden={!!selectedFactor}><Candidates api={api} openFactor={openFactor}/></div>}
 </>}
 {tab==='performance'&&(!selectedFactor?candidateView?null:<section className="card">
   <div className="card-head"><h2>未入库因子</h2></div>
   <div className="filters">
     <input aria-label="搜索因子" placeholder="名称、任务或公式" value={factorQuery} onChange={e=>setFactorQuery(e.target.value)}/>
     <select aria-label="因子状态" value={factorFilter} onChange={e=>setFactorFilter(e.target.value)}><option value="">全部状态</option>
       {['candidate','rejected','superseded'].map(x=><option key={x} value={x}>{statusNames[x]}</option>)}
     </select>
     <select aria-label="因子引擎" value={engineFilter} onChange={e=>setEngineFilter(e.target.value)}><option value="">全部引擎</option>
       {Object.keys(engineNames).map(x=><option key={x} value={x}>{engineNames[x]}</option>)}
     </select>
   </div>{factorTable(matchingFactors)}
 </section>:<>
   <nav className="actions factor-back" aria-label="因子表现导航">
     <button className="secondary" onClick={()=>returnToFactors()}>← {({library:'返回因子库',tree:'返回任务结果',operators:'返回算子库'} as Row)[factorOrigin.current.tab]||(candidateView?'返回候选因子库':'返回因子列表')}</button>
     {factorOrigin.current.tab!=='performance'&&<button className="ghost" onClick={()=>{setCandidateView(false);returnToFactors('performance')}}>查看其他未入库因子</button>}
   </nav>
   <FactorDetails factor={selectedFactor} dataset={datasetName(lookupDataset(selectedFactor.dataset_id))}
     task={taskById.has(selectedFactor.task_id)?displayTask(taskById.get(selectedFactor.task_id)!):undefined}
     openTask={()=>openTask(selectedFactor.task_id)}/>
   <FactorReport key={selectedFactor.id} factor={selectedFactor} busy={busy} action={action} openFactor={openFactor} relatedFactorName={relatedFactorName}
     onRefresh={async()=>setSelectedFactor(await api('/factors/'+selectedFactor.id))}/>
 </>)}
 
 </div></>;
}

function ResearchTree({nodes,select}:{nodes:Row[],select:(node:Row)=>void}){const ordered=[...nodes].reverse();const positions:Row={};for(let i=0;i<ordered.length;i++){const n=ordered[i];const parent=positions[n.parent_id];positions[n.id]={x:24+(parent?parent.depth+1:0)*255,y:22+i*86,depth:parent?parent.depth+1:0};}if(!ordered.length)return <div className="empty">尚未产生研究节点</div>;const width=Math.max(...Object.values(positions).map((p:any)=>p.x))+260,height=ordered.length*86+30;return <div className="tree-scroll"><div style={{position:'relative',width,height}}><svg width={width} height={height} style={{position:'absolute',inset:0}}>{ordered.filter(n=>positions[n.parent_id]).map(n=>{const p=positions[n.parent_id],c=positions[n.id];return <path key={n.id} d={`M${p.x+222},${p.y+30} C${p.x+240},${p.y+30} ${c.x-20},${c.y+30} ${c.x},${c.y+30}`} fill="none" stroke="#b7cfc4"/>})}</svg>{ordered.map(n=><button key={n.id} className={'tree-node '+n.status} style={{left:positions[n.id].x,top:positions[n.id].y}} onClick={()=>select(n)}><Badge value={n.status}/><small title={n.expression||n.hypothesis}>{n.expression?factorName(n):n.hypothesis}</small>{n.score!=null&&<small>训练 |IC| {number(n.score)}</small>}</button>)}</div></div>}

function FactorReport({factor,busy,action,openFactor,relatedFactorName,onRefresh}:{factor:Row,busy:boolean,action:(fn:()=>Promise<any>)=>Promise<void>,openFactor:(id:string)=>Promise<void>,relatedFactorName:(id:string)=>string,onRefresh:()=>Promise<void>}){const report=factor.report,s=report.strategy;const[holdout,setHoldout]=useState<Row|null>(null);const[showValidation,setShowValidation]=useState(false);const screening=<><section className="card"><div className="card-head"><h2>因子详情　<Badge value={factor.status}/></h2><span className="badge">{report.purpose==='training'?'训练区间 · 样本内择参':report.purpose==='validation'?(factor.admission_mode==='test'?'验证区间 · 参数择优':'验证区间 · 历史筛选'):'历史测试区间 · 筛选用途'}</span></div><div className="metrics"><Metric title="Pearson IC" value={report.ic}/><Metric title="Sharpe" value={s.sharpe}/><Metric title="年化 Returns · 252 复合" value={s.returns} pct/><Metric title="Turnover · 日均" value={s.turnover} pct/><Metric title="Fitness" value={s.fitness}/><Metric title="最大回撤" value={s.max_dd} pct/><Metric title="回撤恢复 · bar" value={s.max_dd_recovery}/><Metric title="Calmar" value={s.calmar}/><Metric title="胜率 · 完成交易" value={s.winning_rate} pct/><Metric title="已完成交易数" value={s.completed_trades}/><Metric title="缺失填零数" value={report.fill_count}/></div><div className="metriccode mono">Fitness = Sharpe × √( |Returns| / max(Turnover, 0.125) )</div><small>执行价 {report.config.execution_price} · 延迟 {report.config.execution_delay} bar · {factor.price_semantics==='midquote'?'订单簿中间价假设':'行情参考价'} · {report.config.cost_mode==='net'?'扣费净收益':'毛收益'} · {report.config.schedule==='staggered'?'错峰子组合':'整仓调仓'} · {report.config.currency} · {s.recovery_status==='unrecovered'?`回撤尚未恢复，已持续 ${s.elapsed_recovery_bars} bar`:'回撤已恢复或未发生'}</small></section><ParameterTuning tuning={report.parameter_tuning}/><HorizonChart report={report} horizon={report.config.horizon}/>{factor.freeze_id&&<StrategyPnl strategy={s} currency={report.config.currency}/>}<GroupNetValue api={api} factorId={factor.id}/><div className="charts"><section className="card"><h2>Pearson IC 时序</h2><LineChart data={report.ic_series} color="#6982bd"/></section><section className="card"><h2>分位数组合 · 平均远期收益</h2><div style={{display:'flex',alignItems:'end',justifyContent:'space-around',height:180,padding:'20px 0'}}>{Object.entries(report.group_summary||{}).map(([g,v]:[string,any])=><div key={g} style={{textAlign:'center',width:'16%'}}><small>{number(v,true)}</small><div style={{height:Math.max(5,Math.min(130,Math.abs(v||0)*4000)),background:(v||0)>=0?'#68b899':'#d6a494',margin:'8px 0'}}/><small>第 {g} 组</small></div>)}</div><small>远期收益标签统计，不作为重叠持有策略净值。</small></section><section className="card"><h2>每日换手</h2><LineChart data={s.daily_turnover} color="#c4a267"/></section></div>{factor.admission_mode!=='test'&&<section className="card"><h2>入库判定与关联记录</h2>{(factor.freeze_id||report.purpose!=='selection_test')&&<AdmissionChecks decision={factor.decision}/>}<div className="detail-grid"><div><span>决定</span>{reasons[factor.decision?.reason]||factor.decision?.reason||'待判断'}</div>{factor.decision?.ic_threshold_source!=='fixed' && <div><span>绝对 IC 均值门槛 · 严格大于</span>{factor.decision?.checks?.ic==='not_run'?'未检查':factor.decision?.ic_threshold==null?'空库，无额外门槛':number(factor.decision.ic_threshold)}</div>}<div><span>相关性约束</span>因子值绝对 Spearman ≤ {factor.decision?.rho??0.7}</div><div><span>评估区间</span>{report.config.test_start} 至 {report.config.test_end}</div></div>{Object.entries(factor.decision?.correlations||{}).map(([id,value])=><p key={id}><button className="ghost" onClick={()=>openFactor(id)} title={id}>{relatedFactorName(id)}</button>　相关性 {number(value)}</p>)}{factor.replaced_by&&<button className="ghost" onClick={()=>openFactor(factor.replaced_by)}>查看替换它的新因子 →</button>}{(factor.replaces||[]).map((id:string)=><button key={id} className="ghost" onClick={()=>openFactor(id)} title={id}>被替换因子 · {relatedFactorName(id)}</button>)}<details><summary>公式依赖与完整评估配置</summary><pre className="metriccode">{JSON.stringify({fields:factor.fields,operator_versions:factor.operator_versions,evaluation:report.config},null,2)}</pre></details></section>}<section className="card"><h2>Barra 风险归因</h2>{report.attribution.status==='available'?<><small>{JSON.stringify(report.attribution.model)}</small>{Object.entries(report.attribution.contributions).map(([name,data])=><div key={name}><h3>{name}</h3><LineChart data={data as Row[]}/></div>)}</>:<p className="subtitle">{report.attribution.reason}</p>}<label>载入模型与暴露 JSON<input type="file" accept=".json" disabled={busy} onChange={e=>{const file=e.target.files?.[0];if(file)action(async()=>{await api('/factors/'+factor.id+'/attribution','POST',JSON.parse(await file.text()));await onRefresh()})}}/></label></section></>;
 return <><section className="card"><FactorPresentation factor={factor}/></section>
 {factor.freeze_id ? <>
   <IndependentTest api={api} factorId={factor.id} expression={factor.formula_display?.status==='available'?factor.formula_display.math:factor.expression}/>
   {factor.report_range?.[0]&&<IndependentTest api={api} factorId={factor.id} expression={factor.formula_display?.status==='available'?factor.formula_display.math:factor.expression} purpose="report_only"/>}
   {!factor.admission_mode&&factor.status==='active'&&<IndependentTest api={api} factorId={factor.id} expression={factor.formula_display?.status==='available'?factor.formula_display.math:factor.expression} purpose="backfill"/>}
   <details className="card" onToggle={event=>setShowValidation(event.currentTarget.open)}>
     <summary>{report.purpose==='training'?'训练集参数与试算证据':factor.admission_mode==='test'?'验证集参数与试算证据':'历史验证与入库依据'}</summary>
     {showValidation&&<><FinancialEvidence api={api} factorId={factor.id} report={report}/>{screening}</>}
   </details>
 </> : <><PortfolioComparison api={api} factorId={factor.id} report={report} decision={factor.decision}/>{screening}<section className="card"><h2>独立保留区间</h2><p className="subtitle">仅用于报告，不参与准入或研究反馈。</p><button className="secondary" disabled={busy||!report.config.report_start} onClick={()=>action(async()=>setHoldout(await api('/factors/'+factor.id+'/holdout','POST')))}>运行保留区间评估</button>{holdout&&<div className="subpanel"><Metric title="保留区间 IC" value={holdout.report.ic}/><StrategyPnl strategy={holdout.report.strategy} currency={holdout.report.config.currency}/><GroupNetValue key={holdout.id} api={api} factorId={factor.id} holdoutId={holdout.id}/></div>}</section></>}</>;
}
createRoot(document.getElementById('root')!).render(<App/>);





