# Spec Delta

## ADDED Requirements

### Requirement: 主数据源切换
工作台 SHALL 列出兼容的日线与 L1 快照版本，展示频率和来源，按所选版本的可读取源列提供研究字段与价格选择，允许选择分钟或日频聚合。

#### Scenario: 从日线切到盘口
- **WHEN** 用户选择新 L1 版本
- **THEN** 旧预检失效，过期响应被忽略，移除不适用字段与冲突辅助源，提示重新确认价格与周期单位，刷新不得回退至首份日线

#### Scenario: 缺少价格
- **WHEN** 版本没有可用价格列或映射不完整
- **THEN** 标明缺失字段及补充映射办法并阻止提交

### Requirement: 日频工作线程
工作台 SHALL 展示日频并发配置和预检实际线程数。

#### Scenario: 更改配置
- **WHEN** 用户切换并发档
- **THEN** 清除旧预检结果

### Requirement: 全字段选择
工作台 SHALL 提供 L1 全字段快捷配置。

#### Scenario: 快捷配置
- **WHEN** 选择全字段
- **THEN** 展示已选字段和已有统计方法并重置预检

### Requirement: L1 自选研究字段
工作台 SHALL 支持筛选字段和清空选择。

#### Scenario: 选择子集
- **WHEN** 勾选部分字段
- **THEN** 只提交所选研究字段，价格单独绑定
