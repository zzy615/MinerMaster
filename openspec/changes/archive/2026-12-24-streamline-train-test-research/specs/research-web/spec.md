# Spec Delta

## ADDED Requirements

### Requirement: 两段工作台和因子结果
Web SHALL 为新任务默认展示训练与测试，提供历史三段兼容，并展示测试因子衰减。

#### Scenario: 打开新任务及旧因子结果
- **WHEN** 打开新任务及旧因子结果
- **THEN** 新任务无需验证日期，结果有标明样本数的衰减图，旧记录按原口径显示
