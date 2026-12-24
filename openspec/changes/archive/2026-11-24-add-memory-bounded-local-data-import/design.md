# Design

## Context

动机见 proposal.md；行为边界由三个 specs 规定。本次为已有本机 Python/React 项目增量改造。

已观察到：`store.import_file` 使用整文件 pandas reader；`store.read` 遍历年度 Parquet 后 concat；`tasks.run_job` 在筛选标的及构造面板前读取全部字段。内存检查发生在读取之后。`events.py` 的派生和财务关联、`api.py` 的保留区间报告亦读取完整数据；Feather 预览先读全文件。现有 Coordinator 使用 Windows spawn 进程、SQLite 持久任务、默认并发 1；备份复制 datasets/artifacts，尚不描述外部依赖。相关测试位于 tests/test_import_formats.py、test_workspace.py、test_tasks.py、test_connectors_events.py、test_api.py；前端入口为 main.tsx、DataTransforms.tsx，浏览器测试使用独立 .e2e-workspace。

源数据只读抽查：L1 日 Parquet 约 118 万行、10 个 row group，含交易日、日内时间、五档价量、累计/增量成交及陈旧标记；Tardis 同时有 25 档 CSV 和 GZIP 副本，未压缩单文件可超过 1 GB，并有逐笔子目录。daily_data 为分类树，抽查财务 Parquet 含 ts_code、ann_date、f_ann_date、end_date；这些字段不等同于已经确认的可用时间映射。未遍历完整目录，不能视为全库 schema 已确认。

## Goals / Non-Goals

**Goals:**
- 在目录发现、预览、转换、派生和研究物化之前落实资源预检与有限读取，保持 Web 可响应。
- 区分外部只读引用、托管转换结果和可重建缓存，提供可追溯版本与规范路径。
- 在受预算约束的面板上复用现有四引擎及评估，实现实际小范围研究验收。

**Non-Goals:**
- 不将四引擎重写为分布式或完全流式训练，不自动全量转码 F 盘，不移动旧数据目录。
- 不改变收益、标签、缺失处理、准入或固定 rho；不将中间价报告升级为逐笔撮合。
- 不承诺处理任意畸形文件或无限大单条记录；不能安全定界的输入明确拒绝。

## Decisions

### 1. 元数据引用与规范托管布局

保留 SQLite 目录，在 dataset 记录增加 manifest_schema_version=2、storage_mode（external/managed）、dataset_slug、display_name、source_files、partition_semantics、shards、adapter、mapping、lineage 及校验强度。外部路径单独解析，不经过仅允许工作区路径的 store.path；外部文件只允许读取。源清单分页持久化，manifest 引用分段清单，避免一次将百万文件名载入内存。

所有新版本目录采用 specs 规定的 `datasets/<asset_class>/<market>/<data_type>/<frequency>/<source>/<slug>--<id>/v-<version>/`。规范代码使用小写，市场旧值 US/Binance 在新路径映射为 us/binance，保留原展示值及来源；不把行情频率等别名混用。短名校验表达式为 `[a-z0-9]+(?:[_-][a-z0-9]+)*`，最多 32 字符，另拒绝 Windows 保留名。所有段及完整路径进行平台长度、解析后边界和链接逃逸校验，超限报告可调整的短名或工作区根目录，不擅自截断造成重名。

managed 下保存 manifest.json 与 `date=YYYY-MM-DD/part-000000.parquet` 或 `.feather`；external 下只有 manifest 和来源清单。日期含义明确记录为交易日或 UTC 日期，不能从文件名推断后静默确认。每个日期内编号连续，超过六位编号容量时拒绝并要求调整分片配置。display_name 修改不改物理路径。同一数据集的新版本沿用 dataset_id、生成 version_id；旧记录无新增字段时按旧布局解释。

选择引用已有 Parquet，可免除重复磁盘占用；统一先转 Feather 会增加转换成本且无法保证研究面板内存，故不采用。Feather V2 默认 LZ4 用于用户选定的托管分片，Parquet 默认 ZSTD；每个已发布版本固定其格式，不混用扩展名。

### 2. 单一有预算的读取协议

新增 local_data.py、ingestion.py、resources.py（名称可在实现时等价组织）。读取协议接收版本、原始/标准列投影、日期、标的、scan budget，输出有界 RecordBatch 和扫描计数。映射所需时间、symbol、价格、财务 available_at 等作为显式依赖列加入，而非读取全表。

Parquet 按文件/分区、row group 统计过滤及列投影，再顺序 iter_batches；缺少统计时只对选定文件扫描，仍执行预算。读取前检查选定 row group/列块的解压规模；不能因设置 batch_size 就假定底层解码必然小于预算，超出安全额度或无法定界则拒绝并提示先离线重分片。Feather V2 使用 IPC 元数据与 record batch 读取及列投影，禁用 read_feather 全表预览；压缩 record batch 需检查解压上界，无法安全确认时拒绝，不把 mmap 等同于零内存。

CSV/GZIP 用有限字节解析块、显式 schema 和单条记录上限流式读取；保留符号前导零。不支持日期随机跳读时清楚报告顺序扫描；分别统计压缩读取、解压/扫描字节、命中行数。有限预览不转换全文件；达到上限必须说明扫描未完成。限定在途批次为 1，默认关闭预取并限制底层线程，避免多层缓冲放大。

保留 store.read 作为小数据兼容包装，但其拼接也须先估计及执行硬性行数/字节预算；新任务、派生和报告共用读取规划，不保留无界后门。日期/标的过滤在读取层执行，允许有界剩余数据在预算内物化。

### 3. 预算、进程隔离和原子发布

初始默认值（配置可调，界面显示最终有效值）：预览最多 20 行、发现每页 100 项且单次检查最多 1000 项；读取/转换工作进程 512 MiB，批次最多 16384 行及 8 MiB 解码数据，解析字节块 1 MiB、单条记录最多 1 MiB；单分片最多 64 MiB 落盘和 128 MiB 解码数据；每次扫描最多 1 GiB 解压数据、输出最多 5 GiB、执行 300 秒。单分片写后校验大小，超过上限在暂存区有界重分片，不能拆分的单记录拒绝。最多一个数据操作工作进程与一个研究任务，且共同受本机池限制，不能只分别限制。

研究沿用默认 2048 MiB 请求但必须满足本机池。默认池为启动时 available RAM 的 25% 与 4096 MiB 的较小值，扣除服务保留量；不足以满足请求则排队或明确拒绝。每次启动进程前重新检查可用量，并为底层库基线和缓冲预留预算。默认值是保守起点，真实样例验收只能在保持所有预算含义的前提下调整；完整 1 GB 以上 CSV 不保证在默认扫描量内完成。

将预览、转换及大型派生提交到隔离 spawn 工作者。协调器统一管理 data_job 和 mining task 的并发及额度；保存 queued/running/cancelling/completed/failed/interrupted 状态及阶段计数，SQLite 中只保存小型摘要。读、映射、排序和写入前检查下一批预计峰值；RSS 轮询作为第二道监控，并使用 Windows Job Object 的进程提交内存限制作为最终保护，失败时记录 limit_reason。能耗尽虚拟地址空间或异常文件由隔离进程承受，Web 进程不参与大规模解码。

所有写入位于 staging/<job_id>，manifest 记录阶段。完成校验后同卷原子 rename，再以 SQLite 事务登记可用版本；若数据库失败，已 rename 但未登记目录标为孤立待清理，不能查询为可用，重试通过 publication_id 幂等修复。取消及重启不发布部分数据，不宣称能从算法或压缩流中间无损续跑。清理须校验解析路径及作业归属，不跟随外部链接。

### 4. 适配器及事件处理边界

L1 提供待确认映射：instrument_id→symbol，trading_date 与 trade_time 按 Asia/Shanghai 组合为 timestamp；time_offset 的单位和含义须从有界样本与元数据验证后使用。last_px 为成交参考，mid_px 为报价参考；cum_* 原样保存，delta_* 独立保存，差分只在同标的同交易日且顺序有效时执行。stale/long_stale 不静默删除，保留供任务显式选择。

Tardis 从字段与有限样本提出 timestamp 单位建议并要求明确确认，local_timestamp 保留为接收时间；宽表价量映射为盘口快照契约。当前 OrderBook 增量接口依赖序号，新增无交易所序号的独立完整快照路径，不伪造 sequence；乱序、缺档及时间相同多条记录保留稳定源文件/行号次序并执行适配器定义的校验。CSV/GZIP 用日期、交易所、标的和类型识别疑似副本，由用户选择优先副本；可选内容校验也受扫描预算。

daily_data 从目录及文件 schema 提出分类，行情、复权、财务、行业和 Barra 记录分开登记。f_ann_date/ann_date 的优先级、实际可用时刻和交易日规则在映射中明确确认；只有日期而没有可靠日内可用时刻时采用用户确认的保守可用规则并记录，不能自动假定当日开盘已知。风险暴露的模型标识、日期、标的和因子名称缺失时禁止归因但允许保留原文件目录信息。

事件派生按有限批次维护标的/交易日或时间窗口状态，窗口结束后写出 bars；跨批窗口只输出一次。金融 asof join 在选定价格范围内读取必要历史及每标的最近可用值，状态也受预算；需要跨批排序时使用预算内外部归并及暂存空间额度，不能内存累计全部记录。无语义验证的原始事件不能直接传入当前面板引擎。

### 5. 研究计划先于面板构建

新增 input_plan 保存 requested_range、effective_range、symbols、columns、source_version、warmup、source_file_ids、estimated_bytes、budget 和引擎能力。范围包含训练至测试末尾，独立报告按报告范围另建只读计划，缓存键包含所需范围和版本。新任务明确是否全标的；旧任务重跑从原快照恢复，新增预检不能静默减少样本。

规划阶段有限扫描时间/标的元数据，累计有界 cardinality 及选定行数。以 `时间数×标的数×每单元字节×矩阵数` 加原始表、索引、布尔掩码、标签、滚动窗口、评估持仓以及引擎训练状态估计峰值，至少留出 2 倍可变数组余量；GP population/样本和 AlphaForge tensor/predictor 状态单独计入。未知规模不能放行完整物化。读取后在 pivot 前再次核对实际维度与剩余额度，计算阶段持续守卫。

候选生成语法的最大嵌套窗口与已验证自定义算子依赖确定最坏滚动预热，选取每标的所需历史；推导不出的依赖拒绝任务。预算足够时才将有限输入转为 pandas 面板，四引擎复用现有算法。允许训练早期点因历史缺失出现约定的缺失处理，但必须记录不足且不能把预热样本算入目标评估区间。禁止用未来报告数据预热或训练；保持现有标签 embargo 和保留区间隔离。

### 6. API、前端与备份

提供 local-sources 的发现/登记/映射确认接口、data-jobs 的创建/详情/取消，以及研究 input-plan 预检接口。新 Web 数据面板显示 storage_mode、实际路径、短名、显示名、版本、依赖状态和分片清单；任务页显示范围及预算预估。已有小文件同步导入接口保留兼容，但在已知超限时返回指向异步作业的明确错误，不继续无界处理；上传同样受字节预算，预览由隔离工者处理。

提供本地 CLI 的 discover/register/convert/status/cancel 等等价入口以支持可复现调试。备份清单记录 external_dependencies 而不跟随复制 F 盘；恢复对缺失依赖标记 unavailable，提供重定位并校验后重新绑定流程，不能静默改历史源版本。托管数据按 manifest 备份且包含所需清单。

## Risks / Trade-offs

- [外部文件可能原地改写且大小时间不变] → 默认 stat 校验披露弱保证，提供有预算的流式内容哈希；需要强复现的范围转换为托管版本。
- [GZIP 不能低成本随机定位] → 明示扫描成本，可先转换选定文件为分片；达到预算不发布截断版本。
- [Arrow 解码及神经库基线可能显著高于批次数据量] → 检查解码块上界、预留基线、禁用预取、进程内存限制；拒绝不能安全定界的输入。
- [完整分类路径接近 Windows 限制] → 创建前检查全部路径，建议较短 workspace 根目录；不通过缩短 ID 降低唯一性。
- [多标的高频面板远大于原始文件] → 预检笛卡尔积与实际 pivot 前二次检查，超限须缩小范围，不擅自抽样。
- [外部排序、历史预热或最新财务状态也可能变大] → 共用内存和磁盘额度，逐标的有限状态，不能满足则明确停止。

## Migration Plan

1. 增加兼容旧 manifest 的新读取层、资源配置和受测适配器，再接入工作进程及 API。SQLite 使用现有 records 扩展记录类型，manifest 单独版本化，无需搬迁旧文件。
2. 新发布数据采用规范布局；旧读取、备份及重跑均走版本分派，原始目录不变。上线前备份现有工作区并记录服务配置。
3. 前端增加入口和诊断，先对微小真实范围运行，再在显式预算内扩大；保存报告和失败案例后交付。
4. 回滚代码前停止新作业并备份目录；旧程序不理解 external/v2，必须拒绝读取此类版本，不能作为旧格式打开。旧版专用恢复使用升级前备份，新版本数据及记录保留供重新升级恢复，不删除源数据。
