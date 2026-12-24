# mining-tasks Specification

## Purpose

使用户能够在本机用统一任务配置调用不同因子挖掘算法，查询长时间计算的进度与失败原因，并在有限资源下保存可追溯输入、候选输出和执行状态。

## Requirements

### Requirement: 四类引擎统一接入
系统 SHALL 提供 GPlearn、Random Formula Exploration、AlphaForge 和 MinerMaster 四类可执行挖掘引擎，统一接收任务定义并输出候选因子。各引擎 MUST 声明输入形态、算子及运行依赖的兼容能力。

#### Scenario: 切换引擎进行比较
- **WHEN** 用户用相同数据版本、研究模式、目标和评估配置分别运行两个兼容引擎
- **THEN** 两者候选进入同一评估流程，并保留引擎及参数来源

#### Scenario: 算法依赖或输入不兼容
- **WHEN** 所选引擎缺少运行依赖或不支持任务的输入形态
- **THEN** 系统报告具体原因，不能将占位结果标记为成功挖掘

### Requirement: 可复现任务快照
系统 SHALL 保存数据版本、标的范围、字段、模式、预测目标、训练验证测试区间、引擎参数、算子版本、随机种子及预算；MinerMaster SHALL 另保存 LLM 配置、调用记录和记忆版本。重跑 MUST 关联原任务，不承诺外部 LLM 逐字一致。

#### Scenario: 数据更新后重跑历史任务
- **WHEN** 工作区新增数据版本而用户选择重跑一个旧任务
- **THEN** 默认引用旧任务的数据快照，切换新版本需要成为可见的配置变更

### Requirement: 后台生命周期与取消
系统 SHALL 提供排队、运行、完成、失败、取消及中断状态，保存进度和诊断；浏览器关闭 MUST 不终止后台任务。取消 SHALL 在安全边界停止后续工作并保存已产生记录。

#### Scenario: 浏览器关闭后重新打开
- **WHEN** 用户关闭浏览器后重新访问仍在运行的本机服务
- **THEN** 能看到任务当前状态、日志及已完成候选

#### Scenario: 后端异常退出
- **WHEN** 本机服务在任务执行中退出并重新启动
- **THEN** 原任务被明确标记为中断，只有引擎支持且检查点有效时才允许续跑

### Requirement: 本机资源预算
系统 SHALL 支持任务时间、候选次数、并发及内存预算，MinerMaster SHALL 另支持 LLM 调用次数预算。超限 MUST 停止新增工作并报告终止原因。MinerMaster SHALL 记录模型服务提供的 token 用量，MUST NOT 按任务累计 token 量或应用设置的单次 token 上限拒绝调用。

#### Scenario: 挖掘达到调用预算
- **WHEN** MinerMaster 已消耗配置允许的 LLM 调用预算
- **THEN** 调度器停止发起新调用，保留已完成结果并记录预算耗尽状态
