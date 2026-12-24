# 数据工作区契约

持久数据使用 ZSTD 压缩的 Parquet。目录索引分开记录资产类别、市场、交易场所（可选）、数据类型、频率、来源、时区及版本。原字段名称和类型保存于 manifest 的 fields，标准字段映射保存于 mapping。

导入必需元数据：asset_class、market、data_type、frequency、source、timezone。标准时间列为 timestamp，标的列为 symbol；两列必须映射。CSV、Parquet、Feather 均通过同一验证和发布流程。

可重现实例：

```python
import pandas as pd
from minermaster.store import Workspace

store = Workspace('workspace')
frame = pd.DataFrame({'day': ['2024-01-01'], 'ticker': ['A'], 'custom': [1.0]})
meta = dict(asset_class='equity', market='US', data_type='bars', frequency='1d', source='local', timezone='UTC')
record = store.import_frame(frame, meta, {'day': 'timestamp', 'ticker': 'symbol'})
print(store.read(record['id'], columns=['custom']))
```

同标的不同来源不会覆盖；每次发布生成新数据集和不可变版本。财务数据需要 period_end 和 available_at，研究时间以实际可用时间对齐。

旧版本使用 `datasets/<id>/<version>` 和按年分区。新版本按资产、市场、类型、频率、来源、数据集和版本命名，托管数据按日保存 Parquet 或 Feather 分片。外部引用只保存 manifest 与来源清单。发布使用暂存目录及原子重命名，失败不登记可用版本。`read` 支持列、时间和标的过滤。派生数据通过 parent 保存来源和转换参数。详见 [本机数据登记和转换](local-data.md)。

`cache` 仅存可重建中间结果。缓存键需包含公式、算子版本、数据版本、标的与对齐配置。清理缓存不影响源文件、因子或已登记报告。不要手动修改 catalog.sqlite 或历史 Parquet；备份恢复方法见 README。

工作进程按公式标识、算子版本、数据快照、研究模式与时间语义复用实际 Parquet 计算缓存；同一数据版本的跨任务、跨引擎公式不重复计算。清理命令为 `.venv\Scripts\python -m minermaster.cli clear-cache`。数值时间列需要在补充元数据中填写 time_unit（如 s/ms）或 timestamp_format，避免把秒误读为纳秒。
