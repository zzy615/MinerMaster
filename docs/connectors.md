# 来源能力与事件输入

| 来源 | 资产 | 类型 | 频率 |
|---|---|---|---|
| Yahoo chart | 股票、来源支持的期货代码 | K 线 | 1d、1h、1m，历史跨度受来源限制 |
| Binance 公共市场数据 | 加密现货 | K 线 | 1d、1h、1m，按时间分页 |
| 本地导入 | 股票、期货、加密现货及衍生品 | 表格行情、财务、逐笔、订单簿 | 由数据声明 |

在线接口不宣称提供财务、衍生品、历史订单簿。连接器错误区分 unsupported、permission、authentication、rate_limit、network、empty、provider。Binance 使用其官方公共数据域名，参见 https://github.com/binance/binance-spot-api-docs/blob/master/rest-api.md 。Yahoo 使用公开 chart 端点，结构和访问限制由来源决定；不承诺其长期稳定性。

真实接入验证：`python scripts/check_connections.py`，报告位于 `reports/live-connections.json`，数据登记在本地 workspace。脚本只读访问外部服务，不记录密钥。2026-11-20 验证 Yahoo AAPL 日线、Binance BTCUSDT 日线均成功，DeepSeek 返回可用模型 ID `deepseek-flash`。

逐笔标准字段：timestamp、symbol、price、quantity。转换使用左闭右开的窗口、右边界作为输出可用时间。`derive_bars` 保存父数据集版本及聚合参数。

订单簿快照及增量：kind、sequence、bids、asks；档位格式为 `[price, quantity]`，数量零删除档位。区间增量可带 first_sequence；必须覆盖前序号加一。断档后不可成交，需新快照恢复。快照与增量可作为带上述字段的本地表格导入，重建由 `OrderBook.update` 明确执行。

合约数据应在 metadata.contract 中记录 multiplier（正数）、settlement_currency、expiry 或 perpetual。执行策略必须引用该乘数，币种不同时需提供估值转换，不能把名义金额当保证金。
