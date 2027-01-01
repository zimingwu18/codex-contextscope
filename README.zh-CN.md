# ContextScope

[English](README.md) · [简体中文](README.zh-CN.md)

**压缩一次上下文，要再跑几次请求才能回本？**

ContextScope 是一个面向 **OpenAI Codex CLI / Desktop** 真实长程轨迹（`token_usage_record`、`compacted`、`raw_response_completed`、`codex-auto-review`）的离线 Prompt Cache 审计与多模态上下文预算评测框架。采集解析层通过 `TraceAdapter`（`CodexAdapter` / `GenericJSONLAdapter`）与核心归因、载荷统计及策略回放引擎解耦，支持按能力声明扩展至其他 Coding Agent。

[排障报告](docs/zh-CN/TECHNICAL_REPORT.md) · [实验数据与消融](docs/zh-CN/EXPERIMENTS.md) · [架构设计](docs/zh-CN/ARCHITECTURE.md) · [本地使用指南](docs/zh-CN/DEVELOPMENT.md) · [评测协议](docs/zh-CN/BENCHMARK_DESIGN.md)

## 先看一次压缩前后发生了什么

**[本地真实轨迹实测]** 从 310 个 Codex 轨迹文件（磁盘 869 MB，解压 1.11 GB；10,514 条主用量记录与 2,629 条补充完成事件）中筛出 7 个线程的 17 组严格压缩窗口。通过 `compaction_response_id` 区分压缩前普通请求（P）、压缩调用本身（M）和恢复请求（R1）后，压缩后首个普通请求的输入中位数下降了 **90.57%**，未缓存输入中位数却变成原来的 **8.96 倍**（若误把 M 当基线会高估成 33.2 倍）。

| 请求位置 | 输入 Token 中位数 | 未缓存输入 Token 中位数 | 缓存输入占比中位数 |
|---|---:|---:|---:|
| 压缩前的普通请求（P） | 244,729 | 1,287 | 99.59% |
| 压缩调用本身（M） | 245,507 | 347 | 99.90% |
| 压缩后第 1 次普通请求（R1） | 23,078 | 11,535 | 50.78% |
| 压缩后第 4 次普通请求（R4） | 29,439 | 1,150 | 95.66% |

* 17 组中有 **16 组**未缓存输入上升（逐对中位比 8.99 倍，配对差中位数 +10,244），唯一长尾下降样本（432,654 → 8,228）使总量反向变化（−245,840）。原始轨迹留在本机，[脱敏数值切片与筛选规则](docs/zh-CN/EVIDENCE.md)说明了口径差异。
* **跨文件镜像去重**：2,377 条 `raw_response_completed` 补充事件与另一文件中的主用量记录完全重叠，直接相加会产生 **15.38%** 的本地统计高估（无计费错误证据）。
* **多模态长尾与去重上限**：7,770 条工具返回行中，含图/音频的 712 条（9.16%）占全部序列化体积的 **96.58%**；精确图片哈希去重仅能削减 2.85% 图片字节，解析器在内存内完成哈希计数且不导出任何原始 URL 或摘要。

## 30 秒 Quickstart

在仓库根目录使用 Python 3.11+。安装依赖后可完全离线运行，无需模型密钥或个人日志。

```bash
python -m pip install -e ".[test]"
python -m contextscope analyze --input benchmarks/expected/synthetic.jsonl
python -m benchmarks.run --suite quick --details --output results/demo
```

* 第一条分析命令读取[合成样本](benchmarks/expected/synthetic.jsonl)。检查 JSON 中的 `audit.union_input`，应为 **5,080**；`compaction.curve` 中 P、M、R1 的 `uncached_sum` 依次为 **100、50、200**。
* 分析非 Codex 日志可传入 `--adapter generic`，适配器不支持的维度（如压缩窗口、任务 TTFT）会显式输出 `{"status": "unavailable", "reason": "adapter_unsupported"}`，绝不静默填零。
* 快速回放会打印表格，并在新目录 `results/demo/` 下写入 `report.json`（目录已存在时请换新名称）。

## 策略在哪些场景划算

**[离线模拟结果]** 每个场景运行 16 步、30 个种子。基线 F 在预计输入超过可用容量的 80% 时压缩。联合策略 S 对保留、局部引用和整体压缩做四步成本预测。表中先对每个种子计算 `(S − F) / F`，再取中位数。负值代表 S 开销更低。

| 场景 | 双方完成且证据完整 | 工具载荷字节变化 | 未缓存输入变化 | 归一化成本变化 | 成本变化的 95% 重采样区间 |
|---|---:|---:|---:|---:|---:|
| 中断后恢复 | 30/30 | 0.00% | −21.58% | **−17.79%** | −19.89% 至 −16.14% |
| 多模态密集 | 26/30 | −44.55% | −22.08% | **−8.49%** | −10.38% 至 −5.01% |
| 长工具链 | 24/30 | 0.00% | +14.86% | **+7.52%** | −9.96% 至 +9.41% |

**适用边界**：媒体回放使用带证据标签的合成内容块；字节、Token、缓存存活和价格均为实验参数；证据完整仅表示所需事实可取回。64 步时三类场景均无满足该条件的 F/S 配对，因此不报告节省比例。这里没有测量线上账单或真实编程任务通过率。

## 架构与数据流

```mermaid
flowchart LR
    A["本地 Agent 轨迹<br/>(Codex JSONL/.zst 或通用 JSONL)"] --> B["TraceAdapter + 能力声明<br/>(CodexAdapter / GenericJSONLAdapter)"]
    B --> C["封闭白名单脱敏与内存哈希计数"]
    C --> D["响应去重与角色归因"]
    D --> E["压缩窗口、空闲时长、工具载荷"]
    E --> F["观测 JSON"]
    G["独立合成工作负载"] --> H["策略回放与缓存模拟"]
    H --> I["配对结果、回本曲线与消融表"]
```

- [适配器层](contextscope/adapters/) 将日志发现与字段映射从核心引擎彻底抽离，新增 Agent 只需实现 `TraceAdapter` 协议、声明 `Capabilities` 并通过[契约测试](tests/test_adapters.py)。
- [轨迹归因](contextscope/ledger.py) 保留主账本与补充来源，隔离用量冲突，避免将跨线程镜像和快照重复计费。
- [窗口与载荷分析](contextscope/observe.py) 用压缩响应 ID 配对，报告剔除原因、负对照、恢复曲线、多模态长尾与图片精确去重比例。
- [回放引擎](contextscope/sim.py) 单列摘要、普通推理与证据取回成本，保留路径超出容量时停止回本比较。

## 复现实验

完整套件覆盖 15 组配置、14 种场景与长度组合、30 个种子，共 **6,300 例**。

```bash
python -m pytest -q
python -m mypy --strict contextscope benchmarks tests tools
python -m benchmarks.run --suite full --output results/benchmark-v1
python -m benchmarks.compare results/benchmark-v1/report.json > results/benchmark-v1/paired.json
python -m benchmarks.forecast > results/benchmark-v1/forecast.json
```

| 想核验的问题 | 在哪里看 |
|---|---|
| 哪些成本比较因为证据缺失被排除？ | `report.json` 的 `summary[].eligible` 和 `policies` |
| 第几步开始回本？ | `report.json` 的 `cases[].payback`，同时检查共同可行长度与失败原因 |
| 降幅来自缓存估值还是间隔信息？ | `paired.json` 的 `groups[].ablation_vs_default` |
| 延后预测中的压缩能否泛化？ | `forecast.json` 的 `holdout` 与 `original` |

## 分析自己的数据

将 `--input` 换成单个 `.jsonl`、`.jsonl.zst` 或含 rollout 文件的本地目录。默认在内存中脱敏并输出统计，源文件只读。若要生成私有事件文件，先阅读[脱敏与抽样说明](docs/zh-CN/DEVELOPMENT.md)。导出目录必须位于输入树和代码仓库之外。

**请勿把真实轨迹、匿名投影或私有统计提交到仓库。** 运行 `python tools/check_release.py --staged` 可在本地检查待提交文件，该命令不会上传任何内容。
