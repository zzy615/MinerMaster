## ADDED Requirements

### Requirement: Active factor details

系统 SHALL 在已入库因子详情展示基本信息、回测指标和同一准入证据池的因子值绝对 Spearman 相关性矩阵。

#### Scenario: Comparable factor evidence is missing

- **WHEN** 同池因子没有可用于计算的证据
- **THEN** 相关性单元格展示不可用。
