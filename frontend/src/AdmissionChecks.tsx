const titles: Record<string, string> = {
  icir:'方向调整 ICIR', rank_ic:'方向调整 Rank IC', rank_icir:'方向调整 Rank ICIR', sharpe: 'Sharpe', calmar: 'Calmar', winning_rate: '胜率', max_dd: '最大回撤',
  ic: '绝对 IC', correlation: '因子值相关性', fitness: 'Fitness',
};
const statuses: Record<string, string> = {
  passed: '通过', failed: '未通过', not_run: '未检查',
  not_applicable: '不适用', conflict: '存在冲突', resolved: '通过替换解决冲突',
};
const percentThreshold = new Intl.NumberFormat('zh-CN', {style: 'percent', maximumFractionDigits: 6});

export function AdmissionChecks({decision}: {decision?: Record<string, any>}) {
  if (!decision?.performance) return null;
  return <div className="subpanel">
    <h3>准入检查 · {decision.cost_mode === 'net' ? '扣费净收益' : '毛收益'}</h3>
    <div className="table-wrap"><table>
      <thead><tr><th>指标</th><th>实际值</th><th>门槛</th><th>判定</th></tr></thead>
      <tbody>{Object.entries(decision.performance).map(([key, item]: [string, any]) => {
        const rate = key === 'winning_rate' || key === 'max_dd';
        return <tr key={key}>
          <td>{titles[key]}</td><td>{item.value == null ? '未定义' : String(item.value)}</td>
          <td>{item.operator} {rate ? percentThreshold.format(item.threshold) : item.threshold}</td>
          <td>{statuses[item.status]}</td>
        </tr>;
      })}
      {decision.ic_threshold_source === 'fixed' && <tr>
        <td>{titles.ic}</td><td>{decision.ic == null ? '未定义' : String(Math.abs(decision.ic))}</td>
        <td>{decision.ic_operator||'>'} {decision.ic_threshold}</td><td>{statuses[decision.checks.ic]}</td>
      </tr>}</tbody>
    </table></div>
    <p className="subtitle">胜率和回撤的实际值以小数显示，1 对应 100%。</p>
    {decision.rule_version==='6'&&<p>因子值绝对 Spearman ≤ {decision.rho} · ICIR 不年化 · 胜率和 Fitness 仅展示</p>}
    <div className="detail-grid">
      {Object.entries(decision.checks).map(([key, status]) =>
        <div key={key}><span>{titles[key]}</span>{statuses[String(status)]}</div>)}
      {decision.fitness?.old && <div><span>冲突 Fitness</span>
        新值 {decision.fitness.new ?? '未定义'} · {Object.entries(decision.fitness.old)
          .map(([id, value]) => id.slice(0, 8) + ' ' + (value ?? '未定义')).join(' / ')}
      </div>}
    </div>
  </div>;
}
