import {useEffect, useState} from 'react';
import {TrainingChoice} from './TrainingChoice';
import {FactorDecay} from './FactorDecay';
import {factorName} from './ResearchNames';

type Row = Record<string, any>;
const direction = (value: number | null) => value === 1 ? '正向' : value === -1 ? '反向' : '未指定';
const testStatus: Record<string, string> = {
  available: '测试报告已就绪', historical: '历史筛选报告', pending: '等待测试',
  queued: '测试排队中', running: '测试进行中', cancelling: '测试取消中', failed: '测试失败',
  cancelled: '测试已取消', interrupted: '测试已中断', completed: '测试完成',
};
const decisions: Record<string, string> = {active: '已入库', rejected: '未通过', candidate: '候选', superseded: '已替换'};

export function FactorPresentation({factor}: {factor: Row}) {
  const display = factor.formula_display;
  const explanation = factor.explanation;
  const hypothesis = explanation?.hypothesis;
  const [copy, setCopy] = useState('');
  async function copyExpression() {
    const versions = Object.entries(factor.operator_versions || {}).map(([name, version]) => name + '@' + version);
    try {
      await navigator.clipboard.writeText([factor.expression, ...versions].join('\n'));
      setCopy('已复制');
    } catch {
      setCopy('可选中原表达式手动复制');
    }
  }
  return <div className="factor-presentation">
    <TrainingChoice data={factor.training_choice}/>
    {factor.fundamental && <p><strong>{factor.fundamental.title}</strong></p>}
    {factor.fundamental && factor.source_plan?.auxiliary_sources?.map((source: Row) =>
      source.financial_schema && <small className="block" key={source.dataset_id}>
        {source.name} · {Object.keys(source.financial_schema).join('、')} · 版本 {source.version}
      </small>)}
    <h3>最终数学公式</h3>
    {display?.status === 'available'
      ? <p className="formula-math">{display.math}</p>
      : <p>数学表示暂不可用{display?.reason && ' · ' + display.reason}</p>}
    {display?.fields?.length > 0 && <p>{display.fields.map((field: Row) =>
      field.name === field.label ? field.name : field.name + '（' + field.label + '）').join('、')}</p>}
    <h3>{hypothesis ? '经济逻辑 · 模型假设' : '计算含义 · 本地说明'}</h3>
    {hypothesis ? <>
      <Hypothesis data={hypothesis} final={factor.expression}/>
      {Object.entries(hypothesis.field_roles || {}).map(([name, role]) => <p key={name}>{name} · {String(role)}</p>)}
      <p>提议方向 {direction(hypothesis.expected_direction)} · 最终策略方向 {direction(explanation.final_direction)}</p>
      {explanation.proposed_expression && explanation.proposed_expression !== factor.expression &&
        <small>择参后的实际公式见上方，保留提议时的经济假设。</small>}
    </> : <>
      {explanation?.mechanics && <p>{explanation.mechanics}</p>}
      <p>没有可追溯的经济假设。</p>
    </>}
    {display?.operators?.length > 0 && <details>
      <summary>运算定义与预热</summary>
      <p>历史依赖 {display.history_bars} bar</p>
      <ul>{display.operators.map((item: Row) =>
        <li key={item.name}>{item.name}@{item.version} · {item.description}</li>)}</ul>
    </details>}
    <details open={display?.status !== 'available' || undefined}>
      <summary>原始表达式与版本</summary>
      <p className="mono">{factor.expression}</p>
      {Object.keys(factor.operator_versions || {}).length > 0 &&
        <p className="mono">{Object.entries(factor.operator_versions).map(([k, v]) => k + '@' + v).join('、')}</p>}
      <button type="button" className="ghost" onClick={copyExpression}>复制原始表达式与版本</button>
      {copy && <small role="status">{copy}</small>}
    </details>
  </div>;
}

export function TaskResults({api, task, progress, openFactor}: {
  api: (path: string, method?: string, body?: any, signal?: AbortSignal) => Promise<any>,
  task: Row, progress?: Row, openFactor: (id: string) => void,
}) {
  const [rows, setRows] = useState<Row[] | null>(null);
  const [error, setError] = useState('');
  const signature = (task.result_ids || []).join(',');
  useEffect(() => {
    if (!signature) return;
    const controller = new AbortController();
    api('/tasks/' + task.id + '/results', 'GET', undefined, controller.signal).then(result => {
      setRows(result);
      setError('');
    }).catch(exc => {if (!controller.signal.aborted) setError(exc.message);});
    return () => controller.abort();
  }, [api, task.id, signature, progress?.judged, progress?.failed]);
  if (!signature) return null;
  return <section className="card">
    <h2>任务结果</h2>
    {error && <p role="alert">{error}</p>}
    {!error && !rows && <p role="status">读取最终因子…</p>}
    {rows?.map((factor, i) => <article className="subpanel" key={factor.id}>
      <h3>{factorName(factor)}</h3>
      <p>候选 {i + 1} · {decisions[factor.status] || factor.status} · {testStatus[factor.test_status] || factor.test_status}</p>
      <FactorPresentation factor={factor}/>
      {factor.test_status === 'available' && <details><summary>测试集 IC 衰减 · 仅诊断</summary><FactorDecay api={api} factorId={factor.id} data={factor.ic_decay}/></details>}
      <button type="button" className="secondary" onClick={() => openFactor(factor.id)}>查看因子报告</button>
    </article>)}
  </section>;
}


export function Hypothesis({data,final}:{data?:Row,final?:string}){
 if(!data?.formula) return data?.mechanism?<p>{data.mechanism}</p>:null;
 return <section className="subpanel" style={{overflowWrap:'anywhere'}}>
   <h3>研究假设 · 待检验</h3>
   {Object.entries({observation:'01 历史观察',knowledge:'02 金融理论',justification:'03 收益预测依据',specification:'04 量化方案与窗口',formula:'05 提议公式'}).map(([key,label])=>
     <div key={key}><strong>{label}</strong><p className={key==='formula'?'mono':''}>{data[key]}</p></div>)}
   {final&&final!==data.formula&&<p>择参后公式　<code>{final}</code></p>}
 </section>;
}
