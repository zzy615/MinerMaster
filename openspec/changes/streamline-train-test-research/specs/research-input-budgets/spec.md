# Spec Delta

## ADDED Requirements

### Requirement: 多源日线预检加速
预检 SHALL 按真实任务范围保留时点、冲突、资格和预算核对，按阶段报告进度。

#### Scenario: 预检已有日线、行业及填补财务任务
- **WHEN** 预检已有日线、行业及填补财务任务
- **THEN** 在原预算内返回有效覆盖或明确的业务阻塞原因，与正式读取匹配
