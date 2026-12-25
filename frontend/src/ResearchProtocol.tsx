type Row = Record<string, any>;

const splitNames = {
  train_end: '训练结束',
  validation_start: '验证开始',
  validation_end: '验证结束',
  test_start: '准入测试开始',
  test_end: '准入测试结束',
};

export type Protocol = {
  validation: boolean;
  horizons: string;
  training: string;
  fixed: string;
  direction: string;
};
export const defaultProtocol: Protocol = {validation: false, horizons: '1, 20', training: '', fixed: '', direction: ''};

export function protocolPayload(protocol: Protocol) {
  return {
    selection_version: protocol.validation ? 0 : 1,
    version: protocol.validation ? 4 : 5,
    horizons: protocol.horizons.split(/[,，\s]+/).filter(Boolean).map(Number),
    training_horizon: protocol.validation && protocol.training ? Number(protocol.training) : null,
    fixed_horizon: protocol.fixed ? Number(protocol.fixed) : null,
    fixed_direction: protocol.direction ? Number(protocol.direction) : null,
  };
}

export function ResearchProtocolFields({evaluation, change, protocol, setProtocol, dataset, directionPeriods}: {
  directionPeriods?: number[];
  evaluation: Row;
  change: (key: string, value: string) => void;
  protocol: Protocol;
  setProtocol: (value: Protocol) => void;
  dataset?: Row;
}) {
  const edit = (key: keyof Protocol, value: string) => setProtocol({...protocol, [key]: value});
  const horizons = directionPeriods ?? protocolPayload(protocol).horizons;
  const validHorizons = horizons.length > 0 && new Set(horizons).size === horizons.length &&
    horizons.every(h => Number.isInteger(h) && h > 0);
  const direction = protocol.direction;
  const splits = Object.entries(splitNames).filter(([key]) => protocol.validation || !key.startsWith('validation_'));
  const phase = protocol.validation ? '验证集' : '训练集';
  const times = splits.map(([key]) => Date.parse(evaluation[key]));
  const chronological = times.every((value, i) => Number.isFinite(value) && (!i || times[i - 1] < value));
  const days = (dataset?.shards || []).map((shard: Row) => shard.path.slice(5, 15)).sort();
  const dataStart: string | undefined = dataset?.scope?.start || days[0];
  const dataEnd: string | undefined = dataset?.scope?.end || days.at(-1);
  const overlap = (start: string, end: string) => !dataStart || !dataEnd ? '登记范围未知' :
    Date.parse(end) < Date.parse(dataStart) || Date.parse(start) > Date.parse(dataEnd) ? '超出已登记范围' : '与登记范围相交';
  return <>
    <label>研究区间<select aria-label="研究区间" value={protocol.validation ? 'three' : 'two'}
      onChange={e => setProtocol({...protocol, validation: e.target.value === 'three',
        horizons: e.target.value==='three' && protocol.horizons==='1, 20' ? '1, 3, 5, 10, 20' : protocol.horizons})}>
      <option value="two">训练 → 测试</option>
      <option value="three">训练 → 验证 → 测试</option>
    </select></label>
    {splits.map(([key, label]) => <label key={key}>{label}
      <input value={evaluation[key]} onChange={e => change(key, e.target.value)} placeholder="ISO 日期或时间"/>
    </label>)}
    <label>独立保留开始 · 可选<input value={evaluation.report_start || ''} onChange={e=>change('report_start',e.target.value)}/></label>
    <label>独立保留结束 · 可选<input value={evaluation.report_end || ''} onChange={e=>change('report_end',e.target.value)}/></label>
    {directionPeriods ? <p>候选周期按各方向分别设置。固定周期须属于每个方向。</p> :
      <label>候选预测周期 / bar<input value={protocol.horizons} onChange={e => edit('horizons', e.target.value)}/></label>}
    {!protocol.validation && <p>训练自动选期 · 输入上下界（1–252），按各范围最小值至最大值逐 bar 扫描，稳定周期取前三，比较前推净 Sharpe。可锁定周期及方向。</p>}
    {protocol.validation && <label>训练预测周期 / bar<input type="number" min="1" value={protocol.training}
      onChange={e => edit('training', e.target.value)} placeholder="留空使用全部候选周期"/></label>}
    <label>固定主周期 / bar<input type="number" min="1" value={protocol.fixed}
      onChange={e => edit('fixed', e.target.value)} placeholder={protocol.validation?'验证 IC':'自动选期'}/></label>
    <label>因子方向<select value={direction} onChange={e => edit('direction', e.target.value)}>
      <option value="">{phase} IC 决定</option><option value="1">正向</option><option value="-1">反向</option>
    </select></label>
    <p className="notice wide">t 为信号 bar，标签从 t+{evaluation.execution_delay} 到 t+{evaluation.execution_delay}+H。
      {' '}主周期为 {protocol.fixed ? `${protocol.fixed} bar` : phase + ' 选出的 H bar'}。
      {evaluation.schedule === 'staggered' ? '每 bar 启动一批，每批持有一个主周期。' : '整仓持有并每隔一个主周期调仓。'}
      {' '}{phase}选择参数，冻结后用测试集评估和准入。
      {!chronological && ' 请检查研究区间的时间顺序。'}
      {(!validHorizons || [protocol.fixed, protocol.validation && protocol.training].some(h => h && (protocol.validation ? !horizons.includes(Number(h)) : Number(h)<Math.min(...horizons)||Number(h)>Math.max(...horizons)))) &&
        ' 训练周期和固定主周期须来自候选预测周期。'}
    </p>
    <p className="subtitle wide">{protocol.validation && <>验证集{overlap(evaluation.validation_start, evaluation.validation_end)} · </>}
      准入测试集{overlap(evaluation.test_start, evaluation.test_end)}。研究预检读取训练范围和所需历史。</p>
  </>;
}
