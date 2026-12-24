## ADDED Requirements

### Requirement: Project validation fields

验证阶段 SHALL 仅构建候选依赖和评估价格的宽面板，并避免将全部字段拼为一个稠密宽表。

#### Scenario: Large equity panel is validated

- **WHEN** 候选公式仅使用任务部分字段
- **THEN** 验证面板仅包含该子集及评估价格，保留时间轴和标的范围。
