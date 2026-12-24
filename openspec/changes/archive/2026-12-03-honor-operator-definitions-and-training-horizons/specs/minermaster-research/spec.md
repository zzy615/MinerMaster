## ADDED Requirements

### Requirement: 模型算子提议兼容和登记身份
系统 SHALL 接收标准的算子候选字段及已观察的等价字段，区分引用和受支持的基础定义。通用计算核名 SHALL 派生稳定语义名称。有效定义 SHALL 通过既有试算后登记，重复及不支持定义 SHALL 可追溯。

#### Scenario: 模型使用可识别的替代键名
- **WHEN** 模型用 new_operator_candidates 提交两个不同的滚动规则
- **THEN** 两个有效定义获得可区分的登记身份并进入下一轮目录。
