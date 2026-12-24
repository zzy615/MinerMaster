# Proposal

## Why

测试集逐 bar 仿真和分组回测耗时，Agent 的基础算子候选限于两个固定核，因子结构缺少复杂度指导。

## What Changes

- 加速测试和分组回测并核验结果一致。
- 支持声明式新基础算子，按语义去重，约束 MinerMaster 因子的复杂度。
- 清理项目可重建缓存，核对时间划分及文献。

## Capabilities

### New Capabilities

### Modified Capabilities

- `minermaster-research`：基础算子候选可描述新语义，公式应适中且使用多种运算。

## Impact

回测、Agent 提案、算子发布与本地缓存。
