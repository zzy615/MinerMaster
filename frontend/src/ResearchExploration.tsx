type Row = Record<string, any>;

const actions: Record<string, string> = {added: '新增方向', paused: '暂停分支', resumed: '恢复分支', continued: '继续试算'};
const reward = new Intl.NumberFormat('zh-CN', {maximumFractionDigits: 5});

export function BranchEvents({events, openNode}: {events: Row[], openNode: (id: string) => void}) {
  if (!events.length) return null;
  return <details open>
    <summary>分支变化</summary>
    <div className="table-wrap"><table>
      <thead><tr><th scope="col">轮次</th><th scope="col">分支</th><th scope="col">动作</th><th scope="col">依据</th>
        <th scope="col">累计尝试</th><th scope="col">{'branch_mean' in events[0]?'分支均分':'累计净奖励'}</th><th scope="col">节点</th></tr></thead>
      <tbody>{events.map(event => <tr key={event.id}>
        <td>{event.round}</td><td>{event.branch_id}</td><td>{actions[event.action] || event.action}</td>
        <td>{event.reason}</td><td>{event.attempts}</td><td>{'branch_mean' in event?(event.branch_mean==null?'待评分':reward.format(event.branch_mean)):reward.format(event.total_reward)}</td>
        <td>{event.node_id && <button type="button" className="ghost" onClick={() => openNode(event.node_id)}>定位节点</button>}</td>
      </tr>)}</tbody>
    </table></div>
  </details>;
}

export function OperatorExploration({round, nodes, openNode}: {
  round: Row, nodes: Row[], openNode: (id: string) => void,
}) {
  const exploration = round.operator_exploration;
  if (!exploration) return null;
  function trials(version: string) {
    const split = version.indexOf('@');
    return nodes.filter(node => node.round > round.number && node.status === 'completed' &&
      node.operator_versions?.[version.slice(0, split)] === version.slice(split + 1));
  }
  return <details open>
    <summary>新基础算子探索</summary>
    <p>模型提议 {(exploration.proposals || []).filter(Boolean).join('、') || '无'}</p>
    {exploration.supplemental && <p>已发起补充提议</p>}
    {(exploration.reason || exploration.trial_error || exploration.followup_error) &&
      <p>{[exploration.reason, exploration.trial_error, exploration.followup_error].filter(Boolean).join(' · ')}</p>}
    {Object.keys(exploration.trial_versions || {}).length > 0 && <p>新版本试算 {
      Object.entries(exploration.trial_versions).map(([id, count]) => id + ' × ' + count).join('、')}</p>}
    {(round.operators || []).map((id: string) => <div key={id}>
      <span>已发布 {id}</span>
      {trials(id).map(node => <button type="button" className="ghost" key={node.id} onClick={() => openNode(node.id)}>
        查看后续试算节点
      </button>)}
    </div>)}
  </details>;
}


