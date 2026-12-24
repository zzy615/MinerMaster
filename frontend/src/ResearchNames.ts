type RecordRow = Record<string, any>;

export const engineNames: Record<string, string> = {
  random: 'Random Formula', gplearn: 'GPlearn', alphaforge: 'AlphaForge · 独立实现', minermaster: 'MinerMaster',
};

export function datasetName(record?: RecordRow) {
  return record?.display_name || record?.name || record?.dataset_slug || '数据集未命名';
}

export function taskName(task: RecordRow, dataset?: RecordRow) {
  const topic = task.engine === 'minermaster' && task.idea?.trim() ||
    (dataset ? datasetName(dataset) : task.evaluation?.mode === 'time_series' ? '时序因子研究' : '截面因子研究');
  const date = task.created_at ? new Date(task.created_at * 1000) : null;
  const stamp = date && !isNaN(date.getTime()) ? new Intl.DateTimeFormat('zh-CN', {
    timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit',
    hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23',
  }).format(date) : task.input_start;
  return [topic, engineNames[task.engine] || task.engine, stamp].filter(Boolean).join(' · ');
}

const fields: Record<string, string> = {
  close: '收盘价', open: '开盘价', openPrice: '开盘价', highestPrice: '最高价', lowestPrice: '最低价',
  high: '最高价', low: '最低价', volume: '成交量', turnoverVol: '成交量', turnoverRate: '换手率',
  turnoverValue: '成交额', marketValue: '市值', vwap: '成交均价', roe: '净资产收益率', revenue: '营业收入',
};
const operators: Record<string, string> = {
  ts_mean: '滚动均值', ts_sum: '滚动求和', ts_std: '波动率', ts_delta: '变动', ts_lag: '滞后',
  ts_max: '滚动最高', ts_min: '滚动最低', ts_rank: '时序排名', cs_rank: '截面排名', cs_zscore: '截面标准化',
  ts_decay_linear: '线性衰减', ts_ema: '指数平滑', ts_corr: '滚动相关', ts_median: '滚动中位数',
  cs_demean: '截面去均值', ts_quantile: '滚动分位数', ts_reg_slope: '滚动回归斜率',
  abs: '绝对值', log: '对数', sqrt: '平方根', clip: '限幅', where: '条件筛选',
  gt: '大于', ge: '大于等于', lt: '小于', le: '小于等于', eq: '等于', ne: '不等于',
  add: '加总', sub: '差值', mul: '乘积', div: '比值', neg: '反向',
};

export function factorName(factor: RecordRow) {
  const expression = String(factor.expression || '');
  const tokens = [...expression.matchAll(/([\p{L}_][\p{L}\p{N}_]*)(\s*\()?|(-?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)/gu)];
  const inputs = [...new Set(tokens.filter(token => token[1] && !token[2]).map(token => {
    const field = token[1];
    return fields[field] || field;
  }))];
  const transformations = [...new Set(tokens.filter(token => token[2]).map(token => operators[token[1]] || token[1]))];
  const parameters = [...new Set(tokens.filter(token => token[3]).map(token => token[3]))].slice(0, 3);
  const subject = inputs.slice(0, 3).join('／') || '公式信号';
  const operation = transformations.slice(0, 2).join('＋');
  return [subject, operation, parameters.length ? parameters.join(' / ') : ''].filter(Boolean).join(' · ');
}
