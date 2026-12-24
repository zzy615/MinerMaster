## RENAMED Requirements

- FROM: `### Requirement: 绝对 IC 均值门槛`
- TO: `### Requirement: 固定绝对 IC 门槛`

## MODIFIED Requirements

### Requirement: 候选与正式库分离
系统 SHALL 保存候选因子定义、任务、评估和准入决定，区分候选、正式入库及已被替换状态。拒绝或替换 MUST 保留历史定义和证据。

#### Scenario: 候选未通过准入
- **WHEN** 候选因准入规则被拒绝
- **THEN** 用户仍可查询公式、表现和原因

### Requirement: 固定绝对 IC 门槛
候选通过四项绩效门槛后，系统 SHALL 对空池和非空池要求有效的测试 Pearson IC 满足 abs(IC) > 0.02。

#### Scenario: 严格绝对值边界
- **WHEN** 测试 IC 恰为 -0.02 或 0.02
- **THEN** 候选不通过 IC 门槛

#### Scenario: IC 等于当前均值
- **WHEN** 库内绝对 IC 均值和候选绝对 IC 都为 0.04
- **THEN** 候选通过固定 IC 门槛

#### Scenario: IC 为负但绝对值达标
- **WHEN** 测试 IC 为 -0.021
- **THEN** 通过 IC 门槛并保留原始符号

#### Scenario: 空库首个有效候选
- **WHEN** 池为空且候选绝对 IC 为 0.021
- **THEN** 通过 IC 门槛并继续准入

### Requirement: 准入原子性与决策审计
系统 SHALL 保存库快照、比较口径、rho、规则版本和证据。库状态变化后 SHALL 重新读取当前冲突集合并原子裁决。

#### Scenario: 两个候选并发请求准入
- **WHEN** 先提交的候选已改变正式库
- **THEN** 后提交候选使用最新冲突集合

### Requirement: 正式入库的绩效与风险门槛
系统 SHALL 以任务指定的收益口径和全精度比较 Sharpe > 1、Calmar > 1.5、已完成交易胜率 > 0.55、最大回撤幅度 < 0.25。缺失、无定义和非有限值 MUST 判为未通过。

#### Scenario: 等值
- **WHEN** 某项指标恰等于门槛
- **THEN** 该项未通过

#### Scenario: 包含等号的三个边界
- **WHEN** Calmar 为 2.5、胜率为 0.60、最大回撤为 0.20 且 Sharpe > 1
- **THEN** 候选仍通过绩效门槛

#### Scenario: 严格 Sharpe 或无定义指标
- **WHEN** Sharpe 为 1 或策略绩效指标无定义
- **THEN** 对应检查未通过

### Requirement: 绩效与现有准入规则共同生效
新候选 SHALL 同时满足绩效和固定 IC 门槛。绝对 Spearman 超过 0.7 时 MUST 以严格更高的有效可比 Fitness 原子替换所有冲突因子。系统 SHALL 保留既有历史决定。

#### Scenario: 有冲突且只有部分旧因子可被超越
- **WHEN** 新候选通过绩效和 IC 检查，其 Fitness 只超过部分相关性超限的旧因子
- **THEN** 拒绝准入并保留全部旧因子

#### Scenario: 空池也执行绩效门槛
- **WHEN** 池为空且候选最大回撤为 0.25
- **THEN** 拒绝候选

### Requirement: 可追溯的逐项准入证据
系统 SHALL 保存规则版本、评估口径、指标值、门槛与判定状态。独立保留报告 MUST 保持仅报告用途。

#### Scenario: 绩效拒绝发生在相关性计算前
- **WHEN** 胜率为 0.55 且其余绩效指标通过
- **THEN** 记录胜率未通过并停止库内比较
