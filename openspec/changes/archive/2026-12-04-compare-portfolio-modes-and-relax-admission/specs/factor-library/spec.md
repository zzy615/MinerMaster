## MODIFIED Requirements

### Requirement: 固定绝对 IC 门槛
候选通过四项绩效门槛后，系统 SHALL 对空池和非空池要求有效的测试 Pearson IC 满足 abs(IC) > 0.015。

#### Scenario: IC 等于当前均值
- **WHEN** 库内绝对 IC 均值和候选绝对 IC 都为 0.04
- **THEN** 候选通过固定 IC 门槛

#### Scenario: IC 为负但绝对值达标
- **WHEN** 测试 IC 为 -0.016
- **THEN** 通过 IC 门槛并保留原始符号

#### Scenario: 空库首个有效候选
- **WHEN** 池为空且候选绝对 IC 为 0.016
- **THEN** 通过 IC 门槛并继续准入

#### Scenario: 严格绝对值边界
- **WHEN** 测试 IC 恰为 -0.015 或 0.015
- **THEN** 候选不通过 IC 门槛

### Requirement: 正式入库的绩效与风险门槛
系统 SHALL 以任务指定的收益口径和全精度比较 Sharpe > 0.75、Calmar > 1.0、已完成交易胜率 > 0.50、最大回撤幅度 < 0.30。缺失、无定义和非有限值 MUST 判为未通过。

#### Scenario: 包含等号的三个边界
- **WHEN** Calmar 为 2.5、胜率为 0.60、最大回撤为 0.20 且 Sharpe > 1
- **THEN** 候选仍通过绩效门槛

#### Scenario: 严格 Sharpe 或无定义指标
- **WHEN** Sharpe 为 0.75 或策略绩效指标无定义
- **THEN** 对应检查未通过

#### Scenario: 等值
- **WHEN** 某项指标恰等于门槛
- **THEN** 该项未通过
