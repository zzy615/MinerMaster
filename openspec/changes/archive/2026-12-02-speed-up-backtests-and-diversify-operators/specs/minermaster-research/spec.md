## ADDED Requirements

### Requirement: MinerMaster 新基础算子与候选公式复杂度
MinerMaster SHALL 支持由模型描述受控滚动统计的新语义，验证因果性并拒绝已登记的同义基础算子。新候选公式 SHALL 包含 2 至 8 次有效运算及至少两种运算类型。

#### Scenario: 发布和拒绝不同语义
- **WHEN** 模型提交新的滚动转移统计和已登记语义的别名
- **THEN** 通过试算的新语义可以发布，别名不能发布

#### Scenario: 约束因子复杂度
- **WHEN** 模型提供仅含字段、堆砌相同运算或过长的公式
- **THEN** 这些公式不能进入训练评估
