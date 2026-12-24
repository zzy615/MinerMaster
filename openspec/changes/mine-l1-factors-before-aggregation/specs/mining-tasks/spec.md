# Spec Delta

## ADDED Requirements

### Requirement: L1 新建与回放隔离
脚本和 API SHALL 仅允许新建第二版分钟因子聚合日频或分钟直接研究，历史任务沿用冻结的字段规则及价格语义。

#### Scenario: 历史字段聚合
- **WHEN** 回放旧版 daily 任务
- **THEN** 先聚合原始字段，复制为新任务时须重新选择新版模式并预检

### Requirement: 分钟任务预算和隔离
系统 SHALL 按阶段隔离输入、经验和结果，分钟与日频分池，维持共享 8 GiB 限额，禁止宽表落盘。

#### Scenario: 训练交接
- **WHEN** 训练预检产生临时长表
- **THEN** 仅匹配训练配置可领取一次，冻结测试不得复用，消费、取消或触限后清理，触限立即停止
