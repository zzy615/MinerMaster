# Spec Delta

## ADDED Requirements

### Requirement: 训练内择优和测试衰减
第五版 SHALL 在训练段完成搜索及择优，冻结后执行测试及准入，并按执行延迟计算分滞后单期收益 IC。

#### Scenario: 测试期数据变化或末端标签不足
- **WHEN** 测试期数据变化或末端标签不足
- **THEN** 训练选择不受影响，衰减仅纳入测试期内完整收益对，缺口保持缺失
