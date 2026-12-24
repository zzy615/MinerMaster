# 公式与算子

公式使用受限 AST，不执行 Python 文本。支持字段、有限数字、加减乘除及注册函数。禁止属性、下标、任意函数、负窗口与未来位移。

| 算子 | 语义 |
|---|---|
| add/sub/mul/div、abs/neg/log/sqrt | 数值运算；div 遇到零分母返回 0，与 GPlearn 适配器一致，其他非法值由有效样本填充策略处理 |
| cs_rank/cs_zscore | 同一时点跨标的排名/标准化；只有公式显式调用才处理 |
| ts_mean/ts_std/ts_rank | 沿各标的历史时间窗口计算，窗口不足返回缺失 |
| ts_lag/ts_delta | 正整数历史位移/差分 |
| ts_corr(x,y,n) | 各标的历史 n 个观测的 Pearson 相关 |
| ts_min/ts_max/ts_sum、ts_decay_linear | 完整历史窗口的最小值、最大值、求和、线性加权均值。最新观测权重最大 |
| cs_demean、clip | 截面去均值和数值裁剪。裁剪边界是有序的有限常量 |
| where、gt/ge/lt/le/eq/ne | 按比较条件逐元素选择两个数值分支，例如 `where(gt(volume,0),clip(ts_sum(volume,3),0,100),0)` |

数据输入为宽面板，index 为信号可用时间、columns 为标的。逐笔和订单簿必须先通过显式登记的转换产生唯一面板索引。

注册组合算子示例：

```python
from minermaster.formula import Runtime
from minermaster.store import Workspace
runtime = Runtime(Workspace('workspace'))
runtime.register('smooth', 'ts_mean(x,2)', params=('x',), version='1', publish=True)
```

候选状态的算子不可使用；publish 必须通过输出形状和数值检查。已发布版本不可覆盖。定义标识包含 AST 和所用算子版本；旧任务固定版本，不因新版本发布改变含义。版本化依赖在组合算子注册时固定。

浏览器「算子库」可查签名、版本、可用引擎、历史依赖及正式因子使用情况。复合窗口会累加所需历史，条件表达式将两个数值分支都计入预热及预算。
## 试算与发布

在 Web「算子库」填写名称、版本、计算核和最大窗口，再用合成面板试算并发布。以 `rolling_mad` 为例，登记名称 `rolling_mad_price`、版本 `1` 和最大窗口 `252` 后，MinerMaster 可调用 `rolling_mad_price(close, 20)`。输出与输入面板对齐，最初 19 个 bar 或窗口内有缺失时返回缺失。工作区历史的组合算子可在依赖它的因子详情查阅并按原版本回放。

- `ts_quantile(x,q,window)` 对完整历史窗口作线性插值分位数，q 在 0 至 1 之间。
- `ts_ema(x,span,window)` 用窗口首值初始化，按 2/(span+1) 更新，span 在 1 至 window 之间。
- `ts_reg_slope(x,window)` 计算 x 对窗口内等间距 bar 的最小二乘斜率，至少使用两根 bar。

这三个算子需要完整窗口，窗口不足或输入缺失时返回缺失。MinerMaster 可生成这些算子，目录显示各引擎的可用范围。

## 财报期算子

在 MinerMaster 基本面模式中，财务字段须来自已登记的财报事件。先按自然财季和披露版本计算，再投影到日线。示例 `ts_mean(fin_ttm(revenue),20)` 使用四个连续单季收入再取 20 根交易日线均值。累计流量需同财年相邻季度相减，优先已披露单季原值。缺季、冲突、零基期均保留缺失。

| 写法 | 口径 |
|---|---|
| fin_lag(x,n)、fin_delta(x,n) | 前 n 季、当期减前 n 季，n 为 1 至 400 的整数 |
| fin_single(x)、fin_ttm(x) | 仅限流量，单季度或连续四季之和 |
| fin_yoy(x)、fin_qoq(x) | 流量先转单季，差额除以四季前或一季前的绝对值 |
| fin_stability(x,n) | 连续 n 季的负总体标准差，n 至少为 2 |
| fin_surprise(x) | 本季同比差额按此前八个同比差额的均值和总体标准差标准化，流量用单季 |
| fin_age(x)、fin_decay(x,h) | 首个可用交易日为 0，按市场交易日计数，正半衰期 h 下乘以 2^(-age/h) |

财季算子接受一个财务字段或嵌套财季结果。涉及多个字段时，在各自财季计算后组合，例如 `div(fin_ttm(n_income_attr_p),marketValue)`。财季历史最多回看 400 季，日线预热独立核算。
