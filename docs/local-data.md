# 本机数据登记和转换

在 Web 的「数据获取」打开「本机目录与分片转换」。选择文件后，用「预览所选首个文件」核对字段。外部引用只保存工作区目录和 manifest，源文件按任务范围从原路径读取。托管分片按分类、数据集和版本写入 `datasets`，按日期保存 `part-000000.parquet` 或 `part-000000.feather`。显示名称可以使用中文，目录短名使用小写字母、数字、下划线或连字符。

工作区的 `cache` 保存可重建中间结果，`staging` 保存未发布数据。`.e2e-workspace` 是浏览器自动化的独立测试库。备份清单列出外部引用，移动备份时仍须保留对应源文件。对于以 SHA-256 登记的源文件，可以提交 `rebind` 数据作业，用同内容的文件重新定位。仅以大小和修改时间登记的源文件在迁移后需要登记新版本。

CLI 示例：

```powershell
.venv\Scripts\python -m minermaster.cli discover --source F:\daily_data
.venv\Scripts\python -m minermaster.cli register --request request.json
.venv\Scripts\python -m minermaster.cli convert --request request.json
.venv\Scripts\python -m minermaster.cli data-status --job <作业ID>
.venv\Scripts\python -m minermaster.cli data-cancel --job <作业ID>
```

`request.json` 的 `params` 包含 `paths`、`metadata`、`mapping`，可另设 `fields`、`symbols`、`start`、`end`、`output`。开始和结束按 UTC 时间解释，含两端。下面将一个日频文件转换成 Feather：

```json
{
  "params": {
    "paths": ["F:/daily_data/06_stock_daily/02_raw_prices_derived/2025/2025-01-02.csv"],
    "metadata": {"asset_class":"equity","market":"cn","data_type":"bars","frequency":"1d","source":"daily_data","timezone":"Asia/Shanghai","dataset_slug":"raw_daily"},
    "mapping": {"tradeDate":"timestamp","secID":"symbol","closePrice_raw_derived":"close"},
    "fields": ["close"],
    "output": "feather"
  },
  "budget": {"batch_rows": 16384}
}
```

本地预览、登记和导入使用分批读写，无固定作业内存、累计扫描量或累计写盘额度。默认每批 16,384 行及 8 MiB，每条 CSV 记录 1 MiB，单分片 64 MiB 落盘及 128 MiB 解码数据。登记和导入时的分片转换没有运行时限，支持后台运行和手动取消。预览默认时限为 300 秒，最多展示 20 行。发现每页 100 条，单次检查最多 1,000 个目录条目。Web API 的 `/api/local-data/budget` 返回本地读取参数的有效默认值和共享研究内存额度。

两次以同一短名登记会生成独立的数据集 ID。需要新增同一数据集的版本时，在作业参数中指定现有的 `dataset_id`。工作区路径包含资产、市场、数据类型、频率、来源、短名和数据集 ID；版本目录中可查看 `manifest.json` 及分段源清单。只读引用目录不包含行情分片。已有记录的旧目录仍可读取。

Parquet 可按列和行组统计跳读。CSV/GZIP 在选定文件内顺序扫描，标的或时间筛选不会跳过压缩字节。Feather V2 在读取批次前检查缓冲区大小，外部含字典批次的文件当前会被拒绝。服务同时运行至多一个数据作业和一个研究作业。研究和派生作业受共享内存预算约束。

L1 使用 `adapter: "l1"` 和 `book_kind: "snapshot"`，组合 `trading_date` 与 `trade_time`，将 `instrument_id` 映射为 `symbol`。Tardis 逐笔应明确 `time_unit`，将 `amount` 映射到 `quantity`，保留交易和接收时间。宽表快照使用 `adapter: "tardis_snapshot"`，声明快照类型和时间单位。同名 CSV 与 GZIP 都选中时需要指定 `prefer`。财务关联前应确认报告期和可用时间，不能把公告日期自动解释为开盘可用。

daily_data 财务建议将报告期 `end_date` 映射为 `period_end`，用户确认后将可靠公告字段映射为 `available_at`。按实际时刻读取时使用 `availability_rule: "actual_timestamp"`。只有公告日期时，可明确选择 `"next_calendar_day"` 的保守规则。风险文件可以登记 `risk_model` 模型标识与版本。Barra 归因需要完整且匹配的模型、暴露、因子收益和持仓输入。

### 本地 Tushare 财务表

在「数据获取 → 本地导入」填写 `F:\daily_data\14_financials` 或 01 至 05 子表目录，点击「预览财务目录」。检查分表的字段、公告日期和类型分布。选择子表和可选的字段范围，确认上海时区次自然日规则，再提交登记。外部引用只登记源 Parquet，托管模式可选择 Feather 或 Parquet。06 主营构成缺行级公告时点，07 披露计划用于核对日期。

严格回测需要与实际字段值匹配的首发证据。类型 5 优先，类型 1 仅在能够核验首发时使用，类型 2 用于有证据的单季合并流量。调整后数值与母公司口径只供审阅。预检按字段显示合格覆盖。证据不足的字段按缺失处理，并在所选期间完全没有合格记录时阻断运行。

若有已经核验的原始财报或首发快照，可提供本机 UTF-8 JSONL 文件。每行对应一个子表、一个标的、一个报告期和一个口径，日期使用 ISO 格式，`values` 填写已核验的精确原始值。以下是格式示例。

```json
{"table":"01_tushare_income","symbol":"000001.SZ","period_end":"2024-03-31","published_on":"2024-04-26","kind":"filing","reference":"核验过的原公告编号","version":"首发版本标识","basis":"consolidated","values":{"revenue":123000000}}
```

`kind` 可为 `filing` 或 `snapshot`。快照需附带时区的 `captured_at`，入样时点取其与保守公告时点中的较晚者。系统保存证据文件指纹，并在登记时核对字段值。原始公告及版本的来源凭据由提交者提供。用于单季度口径的记录使用 `basis: "single_quarter"`。在日线任务中将财务表添加为辅助数据集，使用向后匹配。利润表和现金流量表部分流量字段会提供 `__quarter` 选项，从合格的单季记录或同年累计首发值生成。

在任务工作台选定日期起点和标的后，可使用「预检输入预算」查看预计面板占用。页面保留后台作业状态及扫描进度，刷新后可以继续查看。研究预检和挖掘默认使用 2 GiB 扫描额度。测试截止来自评估配置。额外预热可在任务高级参数设置 `warmup_bars`，它只为算子提供历史，不进入训练评分和评估。遇到输入过大时可缩短区间、减少标的和字段。研究引擎仍在内存中计算受限面板。
## 导入整个文件夹

在网页「数据获取 → 本机目录与分片转换」填入本机文件夹路径，点击「导入整个文件夹」。后台会递归扫描全部子目录，无需查找或逐个勾选。支持 CSV、CSV.GZ、Parquet 和 Feather V2，默认登记只读引用。相同路径下同名 CSV 和 CSV.GZ 默认保留压缩副本，也可在「范围与副本选择 JSON」中用 `"prefer":"csv"` 改选。日期、标的和字段不填时保留该目录可导入的数据范围。

软件会尝试识别常用字段。字段结构或数据类型不同的表需按兼容子目录导入，例如日线行情、财务和风险暴露分别导入。发现冲突时会显示冲突文件；发布成功前不会创建可用版本。大型目录建议先用引用模式，转换仍受扫描和落盘额度限制。L1 源文件中零价档位可能附有数量，原始值保留，派生行情不会使用零价报价。
本机研究共享内存上限默认 **8 GiB（8192 MiB）**，可通过 `MINERMASTER_WORKER_MEMORY_MB` 按 MiB 覆盖，重启服务后生效。未指定任务内存时，研究预检和任务默认取共享上限与实时可用内存扣除服务预留后的较小值。高级任务参数中的 `"memory_mb":8192` 会申请完整 8 GiB，须有足够的实际可用内存才能运行。
外部 CSV 的预检成功完成扫描后会留下可清理的批次缓存。正式挖掘选择相同版本、范围和字段时，经源文件校验后可复用。缺少成交价的到期持仓延后到下一笔可用报价才平仓，期末仍缺价的持仓单独记录。
# 同一任务使用多个数据集

在「挖掘任务工作台」选择主行情，再添加辅助数据集并勾选要提供给公式的字段。每个字段使用唯一别名。主行情提供标的、研究时钟、预测参考价和执行价。

辅助行情可选择同一可用时点，低频数据及财务可按最近已可用时点对齐。财务字段仅从实际可用时间开始使用，可配置最大匹配时差。默认按同名标的匹配，也可以使用主标的到辅助标的的显式映射，例如将某个股票映射到对应基准。映射只应用于声明过的标的。

提交前检查各来源的版本、匹配覆盖率及总体内存估算。任务详情保留已生效映射与版本，重跑时读取原版本。缺失辅助值继续沿用研究特征的填充规则。
## 分阶段预检与预热

新版任务的预检默认查看训练阶段，只扫描授权截止前的研究范围和所需预热。工作台显示扫描量、缓存命中与本阶段耗时。任务记录分别提供输入读取和面板构建耗时。托管分片通过日期索引向前找够 bar。外部日线 CSV 完整扫描并确认只覆盖一日后可建立可信日期索引；首次或无法确认日期时沿用预算内扫描。修改版本、字段或范围后重新核对预检。

现有「托管分片」同时支持 Feather V2 和 Parquet。使用相同日期、标的和字段对比读取，通过工作区指标选择适用格式。

## 行业分类辅助数据

在「数据获取」填写 `F:\daily_data\04_industry\01_local_industry_dummies`，确认证券主表路径，可先预览一个分片，再导入目录。证券主表需有带交易所后缀的 `secID`。行业登记校验交易日、短码映射和哑变量，排除无法唯一解释的记录。托管分片只保存日期、证券、原代码、分类标签和分类版本。

在「挖掘任务工作台」选择沪深日线和 MinerMaster，添加行业辅助源，配置上海信号时点。默认类别别名为 `industry_group`。例如 `cs_group_demean(ts_delta(close,5),industry_group)` 可计算五期价格变动在当日同行业中的偏离。行业内有效数不足两只时保留缺失。

严格模式可选择独立证据 CSV，列为 `symbol,effective_date,effective_until,taxonomy,industryID1,available_at,revision,reference`。证券需带交易所，生效起止为 ISO 日期且均含当日，`available_at` 需提供带 UTC 偏移的实际可用时间。版本、值和来源需能对应同一历史记录。按日提供的证据可将起止设为同一天。预检分别给出行业快照匹配与时点验证覆盖，阶段内没有可计算组时报告原因。

只有按交易日整理的历史快照时，可显式选择「历史快照探索」。结果页面保留报告及用途，因子没有正式准入资格。可在「算子库」查看三套 Alpha 来源的记号及不支持原因。
