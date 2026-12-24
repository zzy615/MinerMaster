type Row = Record<string, any>;
export type AuxiliarySource = {
  dataset_id: string;
  version: string;
  time_match: 'exact' | 'asof';
  fields: Record<string, string>;
  symbolMapping: string;
  maxAge: string;
  industry_mode?: 'strict' | 'exploration';
  signal_time?: string;
  financial_mode?: 'verified_original' | 'vendor_disclosure';
};

const options = ['bars', 'financials', 'risk_exposure', 'risk_returns', 'funding', 'industry'];
const reserved = ['timestamp', 'symbol', 'available_at', 'period_end'];
const financialMetadata = ['ann_date', 'f_ann_date', 'report_type', 'comp_type', 'end_type', 'update_flag'];
const quarterFields = ['revenue', 'total_revenue', 'n_income_attr_p', 'net_profit', 'n_cashflow_act'];
const supplierFinancial = /^(01|02|03|04)_/;

export function auxiliaryPayload(sources: AuxiliarySource[]) {
  return sources.map(({symbolMapping, maxAge, ...source}) => {
    if (!source.dataset_id || !Object.keys(source.fields).length) throw new Error('请选择每个辅助数据集和至少一个字段');
    let symbol_map = null;
    try { if (symbolMapping.trim()) symbol_map = JSON.parse(symbolMapping); }
    catch { throw new Error('标的映射需要有效的 JSON 对象'); }
    return {...source, symbol_map, max_age_seconds: source.time_match === 'asof' && maxAge ? Number(maxAge) : null};
  });
}

export function AuxiliarySources({datasets, primary, sources, onChange}: {
  datasets: Row[];
  primary: string;
  sources: AuxiliarySource[];
  onChange: (sources: AuxiliarySource[]) => void;
}) {
  const available = datasets.filter(dataset => dataset.id !== primary && options.includes(dataset.data_type));
  function change(index: number, data: Partial<AuxiliarySource>) {
    onChange(sources.map((source, i) => i === index ? {...source, ...data} : source));
  }
  return <div className="wide">
    <h3>辅助数据集</h3>
    {sources.map((source, i) => {
      const record = available.find(row => row.id === source.dataset_id);
      const financial = record?.financial_profile;
      const imputed = record?.financial_imputation;
      const industry = record?.data_type === 'industry';
      const fields = (record?.fields || []).map((field: Row) => field.mapped_to as string).filter((name: string) =>
        industry ? name === 'industryID1' : !reserved.includes(name) &&
          (!financial || (!financialMetadata.includes(name) && !name.startsWith('_'))));
      if (financial?.startsWith('01_') || financial?.startsWith('03_')) {
        fields.push(...fields.filter((name: string) => quarterFields.includes(name)).map((name: string) => name + '__quarter'));
      }
      return <fieldset className="subpanel" key={i}>
        <legend>辅助来源 {i + 1}</legend>
        <div className="formgrid">
          <label>数据集与版本<select value={source.dataset_id} onChange={event => {
            const next = available.find(row => row.id === event.target.value);
            const industry = next?.data_type === 'industry';
            change(i, {dataset_id: next?.id || '', version: next?.version || '',
              fields: industry ? {industryID1: 'industry_group'} : {},
              industry_mode: industry ? 'strict' : undefined, signal_time: industry ? '15:00' : undefined,
              financial_mode: next?.financial_profile
                ? (supplierFinancial.test(next.financial_profile) && !next.financial_evidence?.counts?.verified
                  ? 'vendor_disclosure' : 'verified_original') : undefined,
              time_match: ['financials', 'industry'].includes(next?.data_type) ? 'asof' : 'exact'});
          }}>
            <option value="">选择已导入数据</option>{available.map(row =>
              <option key={row.id} value={row.id}>{row.display_name || row.name || row.dataset_slug} · {row.data_type} · {row.version.slice(0, 8)}</option>)}
          </select></label>
          {industry ? <>
            <label>行业数据用途<select value={source.industry_mode} onChange={e =>
              change(i, {industry_mode: e.target.value as AuxiliarySource['industry_mode']})}>
              <option value="strict">严格可用时点</option><option value="exploration">历史快照探索</option>
            </select></label>
            <label>上海信号时点<input type="time" required value={source.signal_time}
              onChange={e => change(i, {signal_time: e.target.value})}/></label>
          </> : <label>时间对齐<select value={source.time_match} onChange={e => change(i, {time_match: e.target.value as AuxiliarySource['time_match']})}>
            <option value="exact" disabled={Boolean(financial || imputed)}>同一可用时点</option><option value="asof">最近已可用数据</option>
          </select></label>}
          {financial && <label>财务披露依据<select value={source.financial_mode || 'verified_original'}
            onChange={e => change(i, {financial_mode: e.target.value as AuxiliarySource['financial_mode']})}>
            {supplierFinancial.test(financial) && <option value="vendor_disclosure">供应商披露时点</option>}
            <option value="verified_original">已核验首发原值</option>
          </select></label>}
          {!industry && source.time_match === 'asof' && <label>最大时间差（秒，可选）
            <input type="number" min={1} step={1} value={source.maxAge} onChange={e => change(i, {maxAge: e.target.value})}/>
          </label>}
          <label className="wide">{financial ? '标的映射（留空按已知市场代码匹配）' : '标的映射（留空则同名匹配）'}
            <input value={source.symbolMapping} onChange={e => change(i, {symbolMapping: e.target.value})} placeholder={'{"600000":"000300"}'}/>
          </label>
        </div>
        {financial && <p className="subtitle">{source.financial_mode === 'vendor_disclosure'
          ? '默认次日可用，采用供应商提供的对应披露版本。'
          : !record.financial_evidence ? '该版本暂无独立首发证据。' : '该版本已登记独立首发证据。'}</p>}
        {imputed && <p className="subtitle">条件均值衍生财务比率，按首发可用时点匹配。审计目录 {imputed.audit}</p>}
        {industry && <p className="subtitle">沪深 A 股一级行业 · {source.industry_mode === 'exploration' ?
          '探索结果不能进入正式因子库' : record.industry_evidence ? '已登记时点证据' : '严格模式无法提交：该版本缺少行业可用时点证据。可移除此来源、登记证据或切换历史快照探索。'}</p>}
        {record && <div className="detail-grid">{fields.map((name: string) => {
          const selected = name in source.fields;
          return <div key={name}><label><input type="checkbox" checked={selected} onChange={e => {
            const fields = {...source.fields};
            if (e.target.checked) fields[name] = 'aux' + (i + 1) + '_' + name.replace(/[^\p{L}\p{N}_]/gu, '_');
            else delete fields[name];
            change(i, {fields});
          }}/>{name}</label>{selected && <label>公式别名
            <input value={source.fields[name]} onChange={e => change(i, {fields: {...source.fields, [name]: e.target.value.trim()}})}/>
          </label>}</div>;
        })}</div>}
        <button type="button" className="ghost" onClick={() => onChange(sources.filter((_, index) => index !== i))}>移除此来源</button>
      </fieldset>;
    })}
    <button type="button" className="secondary" disabled={!available.length} onClick={() => onChange([...sources, {
      dataset_id: '', version: '', time_match: 'exact', fields: {}, symbolMapping: '', maxAge: '',
    }])}>添加辅助数据集</button>
  </div>;
}

export function AuxiliarySummary({plan}: {plan?: Row | null}) {
  if (!plan?.auxiliary_sources?.length && !plan?.stock_universe) return null;
  const universe = plan.stock_universe;
  return <div className="subpanel">
    <h3>数据对齐结果</h3>
    <p className="subtitle">合并及研究预计 {(plan.estimated_bytes / 1048576).toFixed(1)} MiB</p>
    {universe && <p>沪深 A 股股票池 · 可选 {universe.eligible} 条 · 剔除北交所 {universe.beijing} 条、B 股 {universe.b_shares} 条、
      ST {universe.st} 条、停牌或未确认开市 {universe.suspended} 条</p>}
    <ul>{(plan.auxiliary_sources || []).map((source: Row, i: number) => <li key={i}>
      <strong>{source.name || source.dataset_id.slice(0, 8)}</strong> · 版本 {source.version.slice(0, 8)} ·
      {' '}{source.industry_mode ? (source.industry_mode === 'strict' ? '严格可用时点' : '历史快照探索') :
        source.time_match === 'asof' ? '最近已可用数据' : '同一可用时点'} · {source.industry_mode ? '当前用途可用' : '匹配'} {(source.coverage * 100).toFixed(1)}%
      {' '}({source.matched_rows}/{source.matched_rows + source.unmatched_rows}) · 读取 {source.rows_read} 行
      <small className="block">{Object.entries(source.fields).map(([name, alias]) => name + ' → ' + alias).join('、')}</small>
      <small className="block">
        {source.symbol_map ? Object.entries(source.symbol_map).map(([key, value]) => key + ' → ' + value).join('、') : '同名标的'}
        {source.max_age_seconds ? ' · 最大时差 ' + source.max_age_seconds + ' 秒' : ''}
      </small>
      {source.industry_mode && <small className="block">行业结构匹配 {source.structural_rows}/{source.total_rows}
        {' · '}时点已验证 {source.verified_rows}/{source.total_rows} · 映射缺失 {source.unmapped_rows} · 冲突 {source.conflict_rows}
        {source.blocked ? ' · 无可计算行业分组' : ''}</small>}
      {source.industry_mode === 'strict' && source.evidence_available === false && <small className="block">
        该版本没有行业时点证据。可登记证据后使用严格模式，或切换到历史快照探索并重新预检。
      </small>}
      {source.financial_imputation && <small className="block">条件均值填补版 ·
        {' '}{Object.entries(source.field_matches).map(([name, count]) => name + ' ' + count + ' 个有效值').join('、')}
      </small>}
      {(source.first_disclosure || source.financial_mode === 'vendor_disclosure') && <small className="block">
        {(source.first_disclosure ? '首发证据' : '供应商披露时点') + ' · 映射 ' + source.mapped_symbols + ' 个标的 · '}
        {Object.entries(source.field_matches).map(([name, count]) => name + ' ' + count + ' 个有效值').join('、')}
        {source.blocked ? ' · 所选区间存在无可用值的字段' : ''}
        {Object.entries(source.evidence_counts || {}).length > 0 &&
          ' · 登记诊断 ' + Object.entries(source.evidence_counts).map(([key, val]) =>
            ({verified:'已核验', duplicate:'重复', excluded_type:'口径排除', unverified:'未核验',
              value_mismatch:'数值不符', invalid_date_or_symbol:'日期或标的无效', conflicting_proof:'证据冲突'} as Row)[key] + ' ' + val).join('、')}
      </small>}
    </li>)}</ul>
  </div>;
}
