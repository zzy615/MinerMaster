import {useEffect, useState} from 'react';
import './local-import.css';

type Row = Record<string, any>;
type Api = (path: string, method?: string, body?: any) => Promise<any>;
const fileDefaults = {asset_class:'equity', market:'cn', data_type:'bars', frequency:'1d',
  source:'local', timezone:'Asia/Shanghai', dataset_slug:'daily_stock'};
const states: Record<string, string> = {
  queued:'排队中', running:'运行中', cancelling:'正在取消', completed:'已完成',
  failed:'失败', cancelled:'已取消', interrupted:'已中断',
};
const stages: Record<string, string> = {discover:'发现文件', validate:'核对字段', import:'处理文件'};
const fitStages: Record<string, string> = {indicator:'读取财务指标', balance:'读取资产负债表',
  fit:'估算缺失值', audit:'生成审计明细', publish:'发布填补数据'};
const pendingStates = ['queued', 'running', 'cancelling'];
const financialJobKey = 'minermaster-financial-jobs';
const profiles: Record<string, string> = {'02_tushare_balancesheet':'资产负债表', '04_tushare_fina_indicator':'财务指标'};
const integer = new Intl.NumberFormat('zh-CN');
const mib = (bytes: number) => (bytes / 1048576).toLocaleString('zh-CN', {maximumFractionDigits:1}) + ' MiB';

export function LocalData({api, onPublished}: {api: Api; onPublished: (id: string, financial?: boolean) => void}) {
  const [path, setPath] = useState('');
  const [files, setFiles] = useState<Row[]>([]);
  const [selected, setSelected] = useState<string[]>([]);
  const [cursor, setCursor] = useState<string | null>(null);
  const [info, setInfo] = useState<Row | null>(null);
  const [job, setJob] = useState<Row | null>(null);
  const [financialJobs, setFinancialJobs] = useState<Row[]>(() => {
    try {
      const ids: unknown = JSON.parse(sessionStorage.getItem(financialJobKey) || '[]');
      return Array.isArray(ids) ? ids.filter(id => typeof id === 'string').map(id => ({id, status:'queued'})) : [];
    } catch { return []; }
  });
  const [securityMaster, setSecurityMaster] = useState('F:\\daily_data\\08_stock_status\\06_current_vendor_reference\\security_master.csv');
  const [industryEvidence, setIndustryEvidence] = useState('');
  const [financialFields, setFinancialFields] = useState<Record<string, string[] | undefined>>({});
  const [financialTables, setFinancialTables] = useState<string[]>([]);
  const [evidence, setEvidence] = useState<Record<string, string>>({});
  const [confirmed, setConfirmed] = useState(false);
  const [error, setError] = useState('');
  const [mode, setMode] = useState('external');
  const [output, setOutput] = useState('parquet');
  const [metadata, setMetadata] = useState('{}');
  const [mapping, setMapping] = useState('');
  const [options, setOptions] = useState('{}');
  const [budget, setBudget] = useState('{}');
  const [busy, setBusy] = useState(false);
  const run = async (fn: () => Promise<void>) => {
    setError('');
    setBusy(true);
    try { await fn(); }
    catch (err) { setError(String(err instanceof Error ? err.message : err)); }
    finally { setBusy(false); }
  };
  useEffect(() => {
    const previous = sessionStorage.getItem('minermaster-data-job');
    if (previous) api('/data-jobs/' + previous).then(setJob).catch(() => sessionStorage.removeItem('minermaster-data-job'));
  }, []);
  useEffect(() => {
    if (job) sessionStorage.setItem('minermaster-data-job', job.id);
    if (job?.status === 'completed' && job.operation === 'preview') setInfo(job.result);
    if (job?.status === 'completed' && job.operation === 'financial_preview') {
      setFinancialTables(job.result.tables.filter((table: Row) => table.selected_by_default).map((table: Row) => table.table));
      setFinancialFields({});
      setEvidence({});
      setConfirmed(false);
    }
  }, [job?.id, job?.status]);
  useEffect(() => {
    sessionStorage.setItem(financialJobKey, JSON.stringify(financialJobs.map(item => item.id)));
    const pending = financialJobs.filter(item => pendingStates.includes(item.status));
    if (!pending.length) return;
    let active = true;
    const timer = window.setTimeout(async () => {
      const results = await Promise.allSettled(pending.map(item => api('/data-jobs/' + item.id)));
      if (!active) return;
      const updates = new Map<string, Row>();
      const children = new Set<string>();
      results.forEach((result, index) => {
        if (result.status !== 'fulfilled') {
          const previous = pending[index];
          if (String(result.reason).includes('未找到 data_job')) {
            updates.set(previous.id, {...previous, status:'failed', error:'找不到保存的财务作业'});
          }
          return;
        }
        const item = result.value;
        updates.set(item.id, item);
        if (item.status === 'completed' && item.result?.dataset_id) onPublished(item.result.dataset_id, true);
        const fill = item.result?.imputation;
        if (fill?.job_id) children.add(fill.job_id);
      });
      setFinancialJobs(items => {
        const known = new Set(items.map(item => item.id));
        return [...items.map(item => updates.get(item.id) || item),
          ...[...children].filter(id => !known.has(id)).map(id => ({id, operation:'financial_imputation', status:'queued'}))];
      });
    }, 900);
    return () => {active = false; window.clearTimeout(timer);};
  }, [financialJobs]);
  useEffect(() => {
    if (!job || !['queued', 'running', 'cancelling'].includes(job.status)) return;
    const timer = window.setInterval(() => {
      api('/data-jobs/' + job.id).then(current => {
        setJob(current);
        if (current.status === 'completed' && current.operation === 'preview') setInfo(current.result);
        if (current.status === 'completed' && current.result?.dataset_id) {
          onPublished(current.result.dataset_id, current.result.data_type === 'industry');
        }
      }).catch(err => setError(String(err)));
    }, 800);
    return () => window.clearInterval(timer);
  }, [job?.id, job?.status]);

  async function scan(more: boolean) {
    if (!more && cursor) await api('/local-data/discover/' + cursor, 'DELETE');
    const page = await api('/local-data/discover', 'POST', more ? {cursor} : {path});
    setCursor(page.cursor);
    setFiles(current => more ? [...current, ...page.files].slice(-200) : page.files);
    if (!more) setSelected([]);
  }

  const pending = job && ['queued', 'running', 'cancelling'].includes(job.status);
  const current = job?.progress;
  const phase = current?.phase || (job?.operation === 'publish' ? 'import' : '');
  const done = phase === 'validate' ? current?.files_checked : current?.files_processed;
  const total = current?.files_total;
  const measured = pending && !['queued','cancelling'].includes(job.status) && done != null && total > 0;
  const activeTitle = job?.operation === 'financial_preview' ? '财务目录预览' :
    job?.operation === 'industry_preview' ? '行业分片预览' : job?.operation === 'preview' ? '字段预览' : '导入作业';
  const financialPath = /(?:^|[\\/])(?:14_financials|0[1-7]_tushare_[a-z_]+)[\\/]?["']?$/i.test(path.trim());
  const industryPath = /(?:^|[\\/])01_local_industry_dummies(?:[\\/]|["']?$)/i.test(path.trim());
  const tables = job?.operation === 'financial_preview' && job.status === 'completed' && job.params.path === path.trim()
    ? job.result.tables as Row[] : [];
  const pairedSources = new Set(financialJobs.flatMap(item => item.result?.imputation?.source_ids || []));
  const submitFolder = () => run(async () => {
    if (financialPath) {
      setJob(await api('/data-jobs', 'POST', {operation: 'financial_preview', params: {path: path.trim()},
        budget: JSON.parse(budget)}));
      return;
    }
    const params = {...JSON.parse(options), folder: path.trim(), metadata: JSON.parse(metadata),
      mapping: JSON.parse(mapping || '{}'), mode, output};
    if (industryPath) {
      params.metadata = {...params.metadata, data_type: 'industry'};
      params.industry = {security_master: securityMaster.trim(), evidence_path: industryEvidence.trim() || undefined};
    }
    setJob(await api('/data-jobs', 'POST', {operation: 'publish_folder', params, budget: JSON.parse(budget)}));
  });
  const submitFinancial = () => run(async () => {
    for (const table of tables.filter(item => financialTables.includes(item.table))) {
      const result = await api('/data-jobs', 'POST', {operation: 'publish_folder', budget: JSON.parse(budget), params: {
        folder: table.path, mode, output, fields: financialFields[table.table],
        financial: {confirmed, evidence_path: evidence[table.table]?.trim() || undefined},
      }});
      setFinancialJobs(items => [...items, result]);
    }
  });
  return <section className="import-workspace" aria-labelledby="local-import-title">
    <header className="import-banner">
      <div><h2 id="local-import-title">从本机导入</h2>
        <p>整目录批量登记源文件，或转为 Feather V2、Parquet 分片。</p></div>
    </header>
    <div className="import-columns">
    <div className="card import-setup">
    <h3>导入设置</h3>
    {error && <p className="import-error" role="alert">{error}</p>}
    <div className="formgrid">
      <label>文件或目录<input value={path} onChange={e => {setPath(e.target.value);setFiles([]);setSelected([]);}}
        placeholder="F:\daily_data\06_stock_daily\02_raw_prices_derived"/></label>
      <label>登记方式<select value={mode} onChange={e => setMode(e.target.value)}><option value="external">外部引用</option><option value="managed">托管分片</option></select></label>
      {mode === 'managed' && <label>输出格式<select value={output} onChange={e => setOutput(e.target.value)}><option value="parquet">Parquet</option><option value="feather">Feather V2</option></select></label>}
      {industryPath && <>
        <label className="wide">证券主表路径<input value={securityMaster} onChange={e => setSecurityMaster(e.target.value)}/></label>
        <label className="wide">行业时点证据 CSV（可选）<input value={industryEvidence} onChange={e => setIndustryEvidence(e.target.value)}/></label>
        <p className="subtitle wide">保留行业口径和证券映射。仅有逐日快照时，可在任务中选择历史快照探索。</p>
        {job?.result?.industry_quality && <p className="wide" role="status">行业校验 ·
          {' '}{job.result.industry_quality.published_rows}/{job.result.industry_quality.rows} 行可用 ·
          {' '}无法映射 {job.result.industry_quality.unmapped} · 多义代码 {job.result.industry_quality.ambiguous} ·
          {' '}哑变量异常 {job.result.industry_quality.bad_dummies} · 重复记录 {job.result.industry_quality.duplicate_keys}</p>}
      </>}
    </div>
    <div className="actions">
      <button disabled={busy || pending || !path.trim()} onClick={submitFolder}>{financialPath ? '预览财务目录' : '导入整个文件夹'}</button>
      {industryPath && <button className="secondary" disabled={busy || pending || !securityMaster.trim()} onClick={() => run(async () => {
        setJob(await api('/data-jobs', 'POST', {operation: 'industry_preview', params: {
          path: path.trim(), security_master: securityMaster.trim(),
        }, budget: JSON.parse(budget)}));
      })}>预览行业分片</button>}
      <button className="secondary" disabled={busy || !path.trim()} onClick={() => run(() => scan(false))}>查找文件</button>
      {cursor && <>
        <button className="secondary" disabled={busy} onClick={() => run(() => scan(true))}>继续扫描</button>
        <button className="secondary" disabled={busy} onClick={() => run(async () => { await api('/local-data/discover/' + cursor, 'DELETE'); setCursor(null); })}>停止扫描</button>
      </>}
    </div>
    <p className="import-hint">整文件夹导入会递归扫描子目录。也可以先查找文件，再选择要预览或导入的条目。</p>
    {tables.length > 0 && <section aria-label="财务子表">
      {tables.map(table => <details className="subpanel" key={table.table}>
        <summary>{table.label} · {table.reason || integer.format(table.rows) + ' 行'}</summary>
        {!table.reason && <>
          <label><input type="checkbox" checked={financialTables.includes(table.table)}
            onChange={e => setFinancialTables(items => e.target.checked ? [...items, table.table] : items.filter(item => item !== table.table))}/>
            登记{table.label}</label>
          <p>ts_code → symbol · end_date → period_end · {table.date_column} → available_at</p>
          <p>报表类型 {Object.entries(table.report_types).map(([key, value]) => key + '（' + value + '）').join('、')}
            {' · '}日期异常 {table.invalid_dates} 行 · {table.evidence_status}</p>
          {table.date_samples[0] && <p>公告 {table.date_samples[0].announcement} · 候选可用时点 {table.date_samples[0].available_at || '无效'}</p>}
          <label>研究字段（逗号分隔，留空登记全部字段）
            <input list={table.table + '-fields'} onChange={e => {
              const fields = e.target.value.split(/[,，]/).map(value => value.trim()).filter(Boolean);
              setFinancialFields(items => ({...items, [table.table]: fields.length ? fields : undefined}));
            }}/></label>
          <datalist id={table.table + '-fields'}>{table.fields.map((field: string) => <option key={field} value={field}/>)}</datalist>
          <p>源字段 {table.fields.join('、')}</p>
          <label>首发证据 JSONL 的本地路径（可留空）
            <input value={evidence[table.table] || ''} onChange={e => setEvidence(value => ({...value, [table.table]: e.target.value}))}/>
          </label>
        </>}
      </details>)}
      <label><input type="checkbox" checked={confirmed} onChange={e => setConfirmed(e.target.checked)}/>
        确认日期精度的公告按上海时区次自然日可用</label>
      <p className="subtitle">同一财务目录的财务指标和资产负债表齐备后，自动在后台生成财务比率填补版。</p>
      <button type="button" disabled={busy || !confirmed || !financialTables.length ||
        financialJobs.some(item => item.operation !== 'financial_imputation' && pendingStates.includes(item.status))}
        onClick={submitFinancial}>登记所选财务子表</button>
    </section>}
    {files.length > 0 && <div className="table-wrap"><table><thead><tr><th>选择</th><th>路径</th><th>字节</th></tr></thead><tbody>
      {files.map(file => <tr key={file.path}>
        <td><input type="checkbox" aria-label={file.path} checked={selected.includes(file.path)}
          onChange={e => setSelected(items => e.target.checked ? [...items, file.path] : items.filter(item => item !== file.path))}/></td>
        <td>{file.path}</td><td>{file.bytes.toLocaleString()}</td>
      </tr>)}
    </tbody></table></div>}
    <details className="import-options">
    <summary>高级设置</summary>
    <div className="formgrid">
      <label>分类、短名及时间定义 JSON<textarea value={metadata} onChange={e => setMetadata(e.target.value)}/></label>
      <label>字段映射 JSON<textarea value={mapping} onChange={e => setMapping(e.target.value)}/></label>
      <label>范围与副本选择 JSON<textarea value={options} onChange={e => setOptions(e.target.value)} placeholder='{"fields":["close"],"start":"2025-01-01","end":"2025-02-01","symbols":["000001.SZ"],"prefer":"csv.gz"}'/></label>
      <label>分批参数 JSON<textarea value={budget} onChange={e => setBudget(e.target.value)} placeholder='{"batch_rows":16384}'/></label>
    </div>
    </details>
    {selected.length > 0 && <div className="actions">
      <button className="secondary" disabled={busy || pending || !selected.length} onClick={() => run(async () => {
        setJob(await api('/data-jobs', 'POST', {operation: 'preview', params: {path: selected[0]}, budget: JSON.parse(budget)}));
      })}>预览所选首个文件</button>
      <button disabled={busy || pending || !selected.length} onClick={() => run(async () => {
        const params = {...JSON.parse(options), paths: selected, metadata: {...fileDefaults,...JSON.parse(metadata)},
          mapping: JSON.parse(mapping || '{"date":"timestamp","symbol":"symbol"}'), mode, output};
        setJob(await api('/data-jobs', 'POST', {operation: 'publish', params, budget: JSON.parse(budget)}));
      })}>{mode === 'external' ? '登记只读引用' : '开始分片转换'}</button>
    </div>}
    {info && <details><summary>原始字段和预览</summary><pre className="metriccode">{JSON.stringify(info, null, 2)}</pre></details>}
    </div>
    <div className="card import-monitor" aria-labelledby="local-import-monitor">
      <h3 id="local-import-monitor">{activeTitle}</h3>
      {financialJobs.map(item => {
        const isFill = item.operation === 'financial_imputation';
        const fill = item.result?.imputation;
        const progress = item.progress;
        const result = item.result;
        return <div key={item.id} className="import-state" data-state={item.status}>
          <p role="status">{isFill ? '财务比率自动填补' : item.params?.folder?.split(/[\\/]/).at(-1) || '财务数据作业'}
            {' · '}{states[item.status] || item.status}
            {isFill && progress?.phase && <span> · {fitStages[progress.phase]}</span>}
          </p>
          {fill?.status === 'waiting' && !pairedSources.has(result.dataset_id) &&
            <p>等待同一目录的{profiles[fill.profile]}后自动填补</p>}
          {fill?.status === 'missing_fields' && <p>{profiles[fill.profile]}需登记字段 {fill.fields.join('、')} 后才能填补</p>}
          {fill?.status === 'reused' && <p>已复用填补版 · 审计目录 {fill.audit}</p>}
          {isFill && progress?.features_total != null && <p>已处理 {progress.features_done ?? 0} / {progress.features_total} 项指标</p>}
          {isFill && result && <p>已估算 {integer.format(result.filled_cells)} 个缺失值 ·
            {' '}回测可读取 {integer.format(result.published_fills)} 个 · 审计目录 {result.audit}</p>}
          {item.error && <p role="alert">{item.error}</p>}
          {isFill && ['queued', 'running'].includes(item.status) && <button className="secondary" disabled={busy}
            onClick={() => run(async () => {
              const cancelled = await api('/data-jobs/' + item.id + '/cancel', 'POST');
              setFinancialJobs(items => items.map(row => row.id === cancelled.id ? cancelled : row));
            })}>取消填补</button>}
          {isFill && ['failed', 'interrupted'].includes(item.status) && <button className="secondary" disabled={busy}
            onClick={() => run(async () => {
              const retry = await api('/data-jobs/' + item.id + '/retry', 'POST');
              setFinancialJobs(items => items.map(row => row.id === retry.id ? retry : row));
            })}>重试自动填补</button>}
        </div>;
      })}
      {!job && <div className="import-state import-idle">
        <strong>暂无导入作业</strong>
        <p>提交后可在这里查看进度或取消作业。</p>
      </div>}
      {job && <>
        <div className="import-state" data-state={job.status}>
          <div role="status">
            <strong>{states[job.status] || job.status}</strong>
            {pending && phase && <span> · {stages[phase]}</span>}
            {current?.files_found != null && <p>找到 {integer.format(current.files_found)} 个文件</p>}
            {measured && <p>{phase === 'validate' ? '已核对' : '已处理'} {integer.format(done)} / {integer.format(total)} 个文件</p>}
            {job.result?.duplicate_copies > 0 && <p>合并 {integer.format(job.result.duplicate_copies)} 个同名副本</p>}
            {job.result?.path && <p className="mono">{job.result.path}</p>}
          </div>
          {job.error && <p className="import-error" role="alert">{job.error}</p>}
        </div>
        {pending && job.status !== 'cancelling' && <progress aria-label={phase ? stages[phase] : '导入作业进度'}
          {...(measured ? {max: total, value: done} : {})}/>}
        {current && <dl className="import-metrics">
          <div><dt>已读取行数</dt><dd>{integer.format(current.rows ?? 0)}</dd></div>
          <div><dt>扫描量</dt><dd>{mib(current.scan_bytes ?? 0)}</dd></div>
          <div><dt>已写入</dt><dd>{mib(current.written_bytes ?? 0)}</dd></div>
          <div><dt>已用时间</dt><dd>{integer.format(Math.floor(current.seconds ?? 0))} 秒</dd></div>
        </dl>}
        <div className="actions">
          {pending && <button className="secondary" disabled={busy || job.status === 'cancelling'}
            onClick={() => run(async () => setJob(await api('/data-jobs/' + job.id + '/cancel', 'POST')))}>取消作业</button>}
          {['failed', 'interrupted'].includes(job.status) && <button className="secondary" disabled={busy}
            onClick={() => run(async () => setJob(await api('/data-jobs/' + job.id + '/retry', 'POST')))}>按原配置重试</button>}
        </div>
      </>}
    </div></div>
  </section>;
}
