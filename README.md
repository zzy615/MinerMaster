# MinerMaster

本机因子研究框架。当前实施进度以 `openspec/changes/build-minermaster-framework/tasks.md` 为准；未勾选能力尚未完成验收，不代表已经交付。

## 安装与启动

已验证 Python 3.12、Node 24，前端最低需要 Node 22.12。在项目根目录执行：

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.lock
.venv\Scripts\python -m pip install -r requirements-gp.lock
.venv\Scripts\python -m pip install -r requirements-neural.lock
npm install --prefix frontend
npm run build --prefix frontend
.venv\Scripts\python -m minermaster.cli init
.venv\Scripts\python -m minermaster.cli serve
```

后端只监听 `127.0.0.1:8765`。健康检查为 `/api/health`，开发前端在另一个终端运行 `npm run dev --prefix frontend`。构建：`npm run build --prefix frontend`。服务退出用 Ctrl+C；浏览器关闭与后端进程生命周期不同。

构建后的工作台直接由后端提供，无需同时运行开发服务器。浏览器操作见 [docs/web.md](docs/web.md)，指标定义见 [docs/evaluation.md](docs/evaluation.md)，引擎及独立 AlphaForge 的实现边界见 [docs/engines.md](docs/engines.md)。

本机大文件请使用「数据获取」中的「本机目录与分片转换」，按需登记外部引用或写入 Parquet/Feather 分片。[本机数据操作与预算](docs/local-data.md)

## 工作区、备份与恢复

默认工作区为项目下 `workspace`，可通过 `MINERMASTER_WORKSPACE` 或 CLI 的 `--workspace` 指定。SQLite 保存目录和结构版本，数据文件按不可变版本存储。未知结构版本会拒绝启动，不自动覆盖。备份目标必须与工作区分离且不存在：

```powershell
python -m minermaster.cli init --workspace workspace
python -m minermaster.cli backup --workspace workspace --destination backups\snapshot-001
python -m minermaster.cli restore --source backups\snapshot-001 --workspace restored-workspace
```

恢复不会覆盖现有目录。备份包含一致的元数据、数据和研究产物，不包含可重建缓存。

## LLM 配置

密钥仅从 `DEEPSEEK_API_KEY` 环境变量读取，不存入任务或仓库。服务地址默认 `https://api.deepseek.com`，可用 `MINERMASTER_LLM_URL` 覆盖；模型由 `MINERMASTER_LLM_MODEL` 指定。任务调用日志必须脱敏，密钥不要放进公式或任务描述。

## 验证

```powershell
python -B scripts/test_workspace.py -q
```

### 测试目录与相似度

从项目根目录运行 `python -B scripts/test_workspace.py -q` 或 `python -B scripts/browser_smoke.py`。测试在系统临时目录中运行，结束时回收本次目录，浏览器诊断留在 reports。强制结束或文件锁可能延迟清理，下次运行检查所有权和进程。遇到跳过提示先核实占用和目录来源。直接运行 pytest 时避免自行指定项目内的 --basetemp。

入库因子相关性默认显示全库，选择主因子查看绝对 Spearman 降序长表。跨池不可比，缺少证据显示不可用。算子库的 AST 图按标准调用树的子树多重集计算 Dice，包含规范名称、参数位置和角色。相同调用结构不能证明定义、经济逻辑或收益相同。

### L1 主源研究

MinerMaster 可选择登记为 l1 的上海时区分钟快照，按源列选择数值字段、标签与执行参考价。脚本在原任务 JSON 增加 `"l1":{"mode":"daily","rules":{"bid_sz_1":"mean","delta_volume":"sum"}}`，指定 dataset_version，evaluation 中 reference_price、execution_price 同设为 last_px 等实际价格字段。分钟使用 `"l1":{"mode":"minute"}`。研究起止时间须覆盖盘中时间，示例结束于 2025-01-03T15:00:00+08:00；标的使用文件中的 000001.XSHE 等标识。按实际快照 bar 计数，午休不合成记录。日频按上海时间 15:00 标记，价格、累计量默认取最后有效值，delta_ 增量默认求和，其他列可选均值或极值。最早下一 bar 执行，参考价不代表真实成交。
原始快照按日有序读取，无新增研究面板缓存。研究计算仍使用内存矩阵，保留正常因子结果与准入证据。L1 与日线共用当日交易资格。按当日 ticker 与交易所映射 secID，排除 B 股、北交所、ST、停牌及状态缺失记录。先用短区间和小股票池预检。只读抽样检查用 python -B -m scripts.check_l1。

### L1 预检交接

外部 L1 训练预检将选定列的分钟快照或日聚合结果按行分批暂存于 workspace/cache/l1-*.arrow，不生成宽表。正式读取校验源文件与内容摘要，单次消费后删除。未使用的文件在后续交接时按一小时过期清理。空间不足、校验不匹配或交接缺失时按源重读，源数据变化需重新登记。冻结测试独立读取。离线复测可运行 python -B -m scripts.bench_l1 minute before 和 after，将 minute 换为 daily 可测日频。before 关闭提前筛选和交接，报告在 reports 下。
