## Why

模型返回的结构化定义因键名变体而丢失，且训练默认只用一个周期。

## What Changes

接收算子定义的已观察键名变体，验证并登记可执行基础语义。训练按候选预测周期构建标签和记录评分。

## Capabilities

### Modified Capabilities

- `minermaster-research`：模型算子提议适配及发布。
- `factor-evaluation`：逐周期训练预测力。

## Impact

模型响应处理、研究训练和工作台。入库现状单独按已完成裁决评估。
