# 引擎与依赖

四类引擎均消费同一版本面板、字段和评估配置，输出经 `Runtime` 重新计算的公式，再由公共评估和准入模块处理。事件数据先在数据获取页面登记转换。任务保存种子、预算、算子版本及输入版本。

| 引擎 ID | 实现 | 依赖 |
|---|---|---|
| random | 有类型和深度限制的随机公式树，稳定标识去重 | 基础依赖 |
| gplearn | GPlearn SymbolicTransformer，按截面或时序训练 IC 自定义适应度 | requirements-gp.lock |
| alphaforge | 依据论文独立编写的生成-预测网络，不是官方代码 | requirements-neural.lock |
| minermaster | DeepSeek + UCB 多方向调度 + 版本化反馈 | 环境变量密钥 |

GPlearn 固定 0.4.2，BSD-3-Clause 项目来源：https://github.com/trevorstephens/gplearn 。使用已验证的 scikit-learn 1.4.2。公式序列化保留完整常数精度；自定义 div 与公共运行时一致，零分母返回 0。GP 内部训练在所给训练样本和预算时间内运行，公共候选数量上限约束发布评估数量，种群及世代另行配置。

独立 AlphaForge 来源：https://arxiv.org/html/2406.18394v5 。遵循论文的 RPN 表达、语法掩码、Gumbel-softmax、质量预测器监督训练、冻结预测器训练生成器及多样性约束。工程采用小型 MLP、可配置序列长度/种子，训练质量用训练 Pearson IC，搜索池用信号 Spearman 多样性筛选；正式库仍执行用户定义的测试区间准入。未实现论文的动态因子组合，不声称其网络规模、全部超参数或收益实验复现。没有复制官方仓库源码。

安装附加依赖：

```powershell
.venv\Scripts\python -m pip install -r requirements-gp.lock
.venv\Scripts\python -m pip install -r requirements-neural.lock
```

基础依赖版本与当前 Python 环境匹配。神经引擎验证所用 torch 为 2.7.1+cu118；无 GPU 环境可安装对应版本的 CPU 构建，当前算法在 CPU 上运行。

真实算法验收（使用清楚标识的合成数据，LLM 会调用外部服务）：

```powershell
.venv\Scripts\python scripts/verify_engines.py
```

报告 `reports/engines.json` 引用真实任务和候选记录。可在命令后仅给一个引擎 ID 重跑，保留其他已验证结果。
# 本机面板规模

四类引擎共用本机输入规划和范围过滤，再在预算内构建面板。GPlearn 的种群和 AlphaForge 的训练状态参与内存估算。滚动预热提供算子历史，超出预热依赖或内存预算的任务会报错。[本机数据登记和转换](local-data.md)

