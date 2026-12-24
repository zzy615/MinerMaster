# 后台任务

API 协调器维护队列，以 Windows spawn 创建独立 Python 工作进程；仅传工作区路径和任务 ID，实际配置从目录快照读取。默认任务并发为 1，不要求多个 LLM 同时运行。

生命周期：queued -> running -> completed/failed/cancelled；取消运行任务先记录 cancelling，再在安全边界或由监控器结束进程。服务关闭将未完成工作标记 interrupted；重启也修复遗留 running 状态。引擎能力声明 checkpoint=false，不假装支持恢复计算。已保存候选和日志仍可查看，可创建新任务重跑。

`POST /api/tasks/<id>/rerun` 保留原数据版本、参数、随机种子及初始算子快照，建立 rerun_of 关联。LLM 仍可读取当前适用经验，实际上下文逐次留档，不承诺服务输出逐字相同。

time_budget 为墙钟秒数，memory_mb 为工作进程 RSS 上限，max_candidates 为公共候选评估数量上限，max_calls 为 LLM 调用次数上限。token 用量用于记录和调度成本。监控器检查资源并终止超限进程。工作进程在候选间检查取消和预算。API 进程不执行算法训练。每个任务有独立随机种子和算子版本映射。

新增引擎必须声明输入类型及依赖，在 `run_job` 接入表达式迭代器，并由公共 candidate 路径计算、评估和留档。不能向正式库直接写入未经评估的假结果。依赖缺失时引擎列表显示不可用；运行期错误记录在任务详情。

验证：`python -m pytest tests/test_tasks.py -q`；API 集成：`python -m pytest tests/test_api.py -q`。网络受限沙箱中需允许本机事件循环。
# 本机输入预检

外部引用及分批转换版本的任务需要选择数据起点、标的和字段。预检会估算原始数据、面板、预热和引擎状态的峰值内存。失败时缩小范围再提交，作业执行阶段会重新核对数据和预算。[本机数据登记和转换](local-data.md)

