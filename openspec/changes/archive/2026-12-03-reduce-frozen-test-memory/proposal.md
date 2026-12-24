## Why

冻结测试回放沿用训练读取范围和字段预算，大型日线任务因此在评估前耗尽内存预算。

## What Changes

- 按冻结公式投影字段。可定位预热的单源截面测试只保留测试与必要前史，并保留原标的类型、排序及补值语义。

## Capabilities

### Modified Capabilities

- `research-input-budgets`：冻结评估的内存范围。

## Impact

影响冻结测试、保留区间与相关分组回放。
