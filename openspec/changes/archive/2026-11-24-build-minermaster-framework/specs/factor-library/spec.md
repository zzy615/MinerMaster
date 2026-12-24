# Spec Delta

## Purpose

保存候选因子及其评估证据，通过明确的 IC 门槛、固定因子值相关性阈值和 Fitness 替换规则维护正式因子库，同时保留历史决策，确保旧因子仅在合格新因子触发替换时退出活跃库。

## ADDED Requirements

### Requirement: 候选与正式库分离
系统 SHALL 保存候选因子定义、任务、评估和准入决定，区分候选、已入库及已被替换状态；拒绝或替换 MUST 不删除其历史定义和证据。

#### Scenario: 候选未通过准入
- **WHEN** 某候选因 IC 或相关性规则被拒绝
- **THEN** 用户仍可查询其公式、表现及具体拒绝原因，但它不计入正式库均值

### Requirement: 绝对 IC 均值门槛
对非空可比较正式因子池 L，系统 SHALL 仅在 abs(IC_new) 严格大于 mean(abs(IC_f), f in L) 时继续相关性准入；IC MUST 使用相同测试区间的 Pearson 口径。空池 SHALL 不设额外 IC 数值门槛，但 IC 及必要评估仍必须有效，不能将无定义 IC 视为合格。

#### Scenario: IC 等于当前均值
- **WHEN** 库内绝对 IC 均值为 0.04 且候选绝对 IC 为 0.04
- **THEN** 候选未通过第一道门槛，不因等于均值而准入

#### Scenario: IC 为负但绝对值达标
- **WHEN** 库内绝对 IC 均值为 0.04 且候选 IC 为 -0.05
- **THEN** 候选通过 IC 门槛，原始 IC 符号和策略方向仍被保留

#### Scenario: 空库首个有效候选
- **WHEN** 可比较正式池为空且候选测试 Pearson IC 为有效值 0.001
- **THEN** 无需额外 bootstrap 阈值即可继续准入流程；若 IC 无定义则要求补评

### Requirement: 因子值绝对相关性准入
系统 SHALL 在同一测试区间对齐的有效因子值上计算 abs(Spearman(f_new, f_old))，对当前可比较池全部因子检查；所有结果不超过当前 rho 时准入。计算对象 MUST 不是滚动 IC 序列，对齐与聚合口径 SHALL 版本化，样本不足或相关性无定义时不得视为零。

#### Scenario: 正负镜像信号
- **WHEN** 新旧因子值相关系数为 -0.9 且当前 rho 为 0.7
- **THEN** 系统以绝对相关性 0.9 判定冲突

#### Scenario: 恰好等于阈值
- **WHEN** 候选与某旧因子的绝对相关性等于当前 rho 且无其他超限项
- **THEN** 该相关性不构成冲突

### Requirement: 冲突集合的 Fitness 替换
通过 IC 门槛后，系统 SHALL 将与新因子绝对相关性大于当前 rho 的全部旧因子组成冲突集合 C；仅当新因子 Fitness 严格大于 C 中每个因子的有效可比 Fitness 时，才以新因子替换整个 C。否则 SHALL 拒绝本次入库且不变更旧因子。

#### Scenario: 优于全部冲突因子
- **WHEN** 冲突因子的 Fitness 分别为 1.0 和 1.2，候选可比 Fitness 为 1.3
- **THEN** 一次性将两者标记为被该候选替换并激活新因子，保留替换关联

#### Scenario: 仅优于部分或发生平局
- **WHEN** 冲突因子的 Fitness 分别为 1.0 和 1.2，候选 Fitness 为 1.2
- **THEN** 拒绝替换，两个旧因子均保持原状态

### Requirement: 固定 rho 约束
系统 SHALL 在准入及替换中统一使用固定 rho = 0.7；轮次反馈、LLM 和调度器 MUST 不更新该值。旧因子 SHALL 仅在后续新因子满足替换条件时被替换，不进行阈值驱动的自动清退。

#### Scenario: 多轮反馈不改变阈值
- **WHEN** MinerMaster 完成多轮挖掘及记忆、算子更新
- **THEN** 后续新因子仍使用 rho = 0.7，既有因子不会因轮次结束自动被移除

#### Scenario: 反馈请求放宽阈值
- **WHEN** LLM 或轮次反馈提出将 rho 修改为 0.8
- **THEN** 系统不应用该修改，仍以 0.7 裁决，绝对相关性 0.75 的候选进入冲突处理

### Requirement: 准入原子性与决策审计
系统 SHALL 为每次准入保存库快照、IC 门槛、相关性结果、Fitness、rho 和策略版本；提交时库已变化 SHALL 重新校验，替换失败 MUST 不留下部分被移除的旧因子。

#### Scenario: 两个候选并发请求准入
- **WHEN** 第二个候选提交时第一个候选已改变正式库
- **THEN** 第二个候选基于最新正式库重算准入决定，不沿用过期均值和冲突集合
