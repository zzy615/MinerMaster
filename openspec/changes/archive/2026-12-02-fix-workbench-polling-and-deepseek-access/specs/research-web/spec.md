## ADDED Requirements

### Requirement: 工作台轻量刷新
工作台 SHALL 使用任务和因子的轻量摘要，单轮后台刷新 SHALL 等待当前轮完成。完整研究报告和轨迹 SHALL 只在需要时读取。

#### Scenario: 历史记录包含完整回测
- **WHEN** 用户打开工作台
- **THEN** 列表只读取展示必需的数据，完整报告可按需打开

#### Scenario: 刷新耗时超过间隔
- **WHEN** 后台刷新仍在处理
- **THEN** 工作台等待后再发起下一轮
