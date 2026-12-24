# Proposal

## Why
真实训练输入预检在 300 秒预算内未完成。用户希望只指定训练及测试区间，并在结果中查看信号随时间的变化。

## What Changes
- 优化本地股票状态、行业及财报预检，在原任务范围内复测。
- 新建任务默认采用两段协议，训练内确定参数、方向与周期，测试只回放。旧任务可按原协议复现。
- 结果页展示冻结测试的逐期单 bar IC 衰减。对照三篇本地论文评估研究流程。

## Capabilities
### New Capabilities
### Modified Capabilities
- `research-input-budgets` 预检效率与可观察性。
- `factor-evaluation` 两段研究及预测衰减。
- `research-web` 工作台和因子结果展示。

## Impact
影响本地预检、任务、冻结报告和 Web。沿用原有时点证据、模型数据白名单和入库门槛。
