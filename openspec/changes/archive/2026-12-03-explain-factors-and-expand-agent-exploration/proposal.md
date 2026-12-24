# Proposal

## Why

任务结果目前以嵌套算子表达式为主，经济依据散落在轮次摘要中。MinerMaster 已用训练奖励分配尝试，但第一次提议后臂集合固定，后续提议只取首项，新基础算子的候选空间也较窄。

## What Changes

- 在任务结果和因子详情默认展示数学公式、字段说明和逐因子经济假设，保留可复制的原始表达式用于复现。
- 为 MinerMaster 设置明确的基础算子探索环节。扩大可审核计算语义，识别重复提议，并将通过验证的新算子用于后续轮次的训练试算。
- 将现有 UCB 调度扩展为任务内可增减活跃方向的多臂老虎机。支持新增、暂停和恢复分支，并展示每次调整的理由和训练证据。
- 因子结果展示适用于全部引擎。算子探索和动态分支适用于 MinerMaster，沿用本地数据隔离和冻结测试准入。

## Capabilities

### New Capabilities

### Modified Capabilities

- `factor-computation`：基于原始表达式与固定算子版本，生成保留计算语义的数学表示。
- `minermaster-research`：主动探索新基础算子，按训练证据动态调度分支，并保存针对候选公式的经济假设。
- `research-web`：在任务结果及因子详情展示公式与经济解释，在研究轨迹展示分支变化及新算子验证和试算。

## Impact

涉及 `formula.py`、`primitives.py`、`research.py`、`tasks.py`、`research_run.py`、`llm.py`、任务与因子详情 API 及前端。沿用公式标识、冻结、缓存和准入接口；旧因子可以使用现有版本生成数学表示。
