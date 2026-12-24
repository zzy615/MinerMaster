# Proposal

## Why

当前因子相关性视图依赖单个锚点，难以了解全库覆盖和最接近的因子。算子库缺少统一结构对照，固定测试工作区还会跨运行累积数据。

## What Changes

- 默认显示当前全部入库因子的热力图，选择主因子后按绝对 Spearman 降序显示其余因子，跨池标明不可比并置底。
- 为全部可见算子构造标准调用 AST，展示两两相似度并解释与定义树的区别。
- 隔离并自动回收浏览器与 Python 测试临时数据，一次性核验并清理旧测试工作区，保留诊断报告。

## Capabilities

### New Capabilities
- `test-workspace-lifecycle` 测试工作区隔离与回收。

### Modified Capabilities
- `research-web` 扩展因子库和算子库的对照视图。

## Impact

涉及 minermaster 的只读查询、前端两个库页面、测试入口和文档。沿用同池准入证据和既有算子版本，不修改准入、挖掘去重或研究数据。
