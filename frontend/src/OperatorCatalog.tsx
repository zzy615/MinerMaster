import {useEffect, useState} from 'react';
import {factorName} from './ResearchNames';

import {Comparison} from './FactorLibraryDetail';
async function loadCalls(path:string,signal:AbortSignal){
  const response=await fetch('/api'+path,{signal});
  const data=await response.json();
  if(!response.ok)throw new Error(data.detail);
  return data;
}

type Row = Record<string, any>;
const categories: Record<string, string> = {
  financial: '财报期', numeric: '数值', time_series: '时序', cross_sectional: '截面', conditional: '条件', custom: '登记算子',
};

export function OperatorCatalog({load, openFactor, api}: {
  load: () => Promise<Row>; openFactor: (id: string) => void; api: (path: string, method?: string, payload?: Row) => Promise<Row>;
}) {
  const [rows, setRows] = useState<Row[] | null>(null);
  const [aliases, setAliases] = useState<Row[]>([]);
  const [error, setError] = useState('');
  const [query, setQuery] = useState('');
  const [category, setCategory] = useState('');
  const [status, setStatus] = useState('');
  const [draft, setDraft] = useState({name: '', version: '1', kernel: 'rolling_mad', max_window: '252'});
  const [trial, setTrial] = useState<Row | null>(null);
  const [busy, setBusy] = useState(false);
  const [published, setPublished] = useState('');
  const fields = {name: '算子名称', version: '算子版本', max_window: '最大窗口'};
  const edit = (field: keyof typeof draft, value: string) => {
    setDraft({...draft, [field]: value}); setTrial(null); setPublished('');
  };

  async function submit(publish: boolean) {
    setBusy(true);
    setError('');
    setPublished('');
    try {
      if (publish && trial) {
        const record = await api('/operators/trial/' + trial.id + '/publish', 'POST');
        setPublished(record.id);
        setRows((await load()).catalog);
      } else {
        const value = await api('/operators/trial', 'POST', {...draft, max_window: Number(draft.max_window),
          params: ['x','window'], expression: ''});
        setTrial(value);
      }
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }
  useEffect(() => {
    let active = true;
    load().then(data => {
      if (active) {setRows(data.catalog); setAliases(data.source_aliases || []);}
    }).catch(err => { if (active) setError(err.message); });
    return () => { active = false; };
  }, []);
  const term = query.trim().toLowerCase();
  const matches = aliases.filter(row => [row.alias, row.source, row.operator, row.note].some(
    value => value?.toLowerCase().includes(term)));
  const names = new Set(matches.map(row => row.operator));
  const available = rows?.filter(row => (!category || row.category === category) &&
    (!status || row.status === status) &&
    (names.has(row.name) || [row.id, row.display_name, row.description].some(text => text?.toLowerCase().includes(term))));

  return <section className="card">
    <h2>算子调用 AST 相似度</h2>
    {rows&&<Comparison key={rows.map(r=>r.id).join(',')} load={loadCalls}/>}
    <div className="card-head"><h2>算子库</h2><button className="secondary" type="button" onClick={() => {
      setError('');
      load().then(data => {setRows(data.catalog); setAliases(data.source_aliases || []);}).catch(err => setError(err.message));
    }}>刷新算子库</button></div>
    <details className="subpanel">
      <summary>试算并发布基础算子</summary>
      <div className="formgrid">
        {Object.entries(fields).map(([field, label]) => <label key={field}>{label}
          <input value={draft[field as keyof typeof draft]} onChange={e => edit(field as keyof typeof draft, e.target.value)}/>
        </label>)}
        <label>基础计算核<select value={draft.kernel} onChange={e=>edit('kernel',e.target.value)}>
          <option value="rolling_mad">滚动中位绝对偏差</option>
          <option value="rolling_max_age">窗口最大值距今</option>
        </select></label>
      </div>
      <div className="actions">
        <button type="button" className="secondary" disabled={busy || !draft.name}
          onClick={() => submit(false)}>合成样本试算</button>
        <button type="button" disabled={busy || !trial?.passed || !!published} onClick={() => submit(true)}>发布算子版本</button>
      </div>
      {trial && <p role="status">{trial.passed ? '试算通过 · 历史 ' + trial.history + ' bar' : trial.error}</p>}
      {published && <p role="status">已发布 {published}</p>}
    </details>
    <div className="formgrid">
      <label>名称或版本<input value={query} onChange={e => setQuery(e.target.value)} placeholder="例如 ts_sum 或 @1"/></label>
      <label>类别<select value={category} onChange={e => setCategory(e.target.value)}>
        <option value="">全部类别</option>{Object.entries(categories).map(([key, value]) => <option key={key} value={key}>{value}</option>)}
      </select></label>
      <label>验证状态<select value={status} onChange={e => setStatus(e.target.value)}>
        <option value="">全部状态</option><option value="verified">已验证</option><option value="candidate">待验证</option>
      </select></label>
    </div>
    {error ? <p role="alert">{error}</p> : !available ? <p role="status">正在读取算子…</p> :
      available.length ? <div className="table-wrap"><table><thead><tr>
        <th>算子与签名</th><th>类别与状态</th><th>发布来源</th><th>定义与历史依赖</th><th>引擎</th><th>正式因子使用</th>
      </tr></thead><tbody>{available.map(row => <tr key={row.id}>
        <td>{row.publication?.source === 'minermaster' ? <>
          <strong className="mono">{row.display_name || row.name}({row.params.join(', ')})</strong>
          <details><summary title={row.id}>{row.publication.task_id.slice(0, 6)} · 第 {row.publication.round} 轮</summary>
            <small className="block mono" style={{overflowWrap:'anywhere'}}>{row.id}</small></details>
        </> : <><strong className="mono">{row.id}</strong>
          <small className="block mono">{row.name}({row.params.join(', ')})</small></>}</td>
        <td>{categories[row.category]}<small className="block">{row.status === 'verified' ? '已验证' : '待验证'}</small></td>
        <td>{row.publication?.source === 'minermaster' ? <>
          MinerMaster · 第 {row.publication.round} 轮<small className="block">任务 {row.publication.task_id.slice(0, 10)}</small>
        </> : row.category === 'custom' ? '手动登记' : '内置'}</td>
        <td>{row.expression || row.description}{row.example && <small className="block">{row.example} · {row.domain}</small>}<small className="block">{row.category === 'financial' ? '财报历史 ' : '历史 bar '}{row.history ?? '未确定'} · {row.output === 'boolean' ? '布尔输出' : '数值输出'}</small>
          {row.requires === 'industry' && <small className="block">需要行业分类参数 group</small>}
          {aliases.some(item => item.operator === row.name) && <small className="block">
            {[...new Set(aliases.filter(item => item.operator === row.name).map(item => item.source))].join('、')}
          </small>}</td>
        <td>{row.engines.join('、') || '暂无可用引擎'}</td>
        <td>{row.factors.length ? <details><summary>{row.factors.length} 个</summary>{row.factors.map((factor: Row) =>
          <button type="button" className="ghost block" key={factor.id} title={factor.expression}
            onClick={() => openFactor(factor.id)}>{factorName(factor)}</button>
        )}</details> : '0 个'}</td>
      </tr>)}</tbody></table></div> : <div className="empty">没有匹配的算子</div>}
    {matches.length > 0 && <details className="subpanel">
      <summary>公开来源映射（{matches.length} 项）</summary>
      <div className="table-wrap"><table><thead><tr><th>来源</th><th>记号</th><th>项目对应</th><th>口径</th></tr></thead>
        <tbody>{matches.map(row => <tr key={row.source + row.alias}>
          <td>{row.source}</td><td>{row.alias}</td><td>{row.operator || '查看口径'}</td>
          <td>{({reuse:'复用',new:'新增',derived:'派生计算',field:'输入字段',
            depends:'有额外条件',unresolved:'待核对'} as Row)[row.disposition]} {row.note}
            <details><summary>来源位置</summary><small>{row.locations.join('、')}</small></details>
          </td>
        </tr>)}</tbody>
      </table></div>
    </details>}
  </section>;
}
