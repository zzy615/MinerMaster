## Why

算子目录需要简洁名称与清楚的计算说明。大范围验证构建宽表时会耗尽内存。已入库因子需要可对照的详情。

## What Changes

- 缩短自动生成的算子标识展示并补足计算说明。
- 按候选依赖读取验证数据，限制宽表构建的临时分配。
- 提供已入库因子的基本信息、回测指标与同期相关性矩阵。

## Capabilities

### Modified Capabilities

- `factor-computation`：基础算子标识及说明。
- `research-input-budgets`：验证面板内存。
- `research-web`：因子详情。

## Impact

影响算子目录、验证阶段和因子详情 API 与前端。
