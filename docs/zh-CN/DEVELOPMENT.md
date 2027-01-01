# ContextScope 本地开发与验证

[English](../DEVELOPMENT.md) · [简体中文](DEVELOPMENT.md)

需要 Python 3.11 或更新版本。建议在独立虚拟环境中，从仓库根目录执行。安装完成后，测试、观测和基准回放都不需要 API 密钥或联网。

```bash
python -m pip install -e ".[test]"
python -m pytest -q
python -m contextscope analyze --input benchmarks/expected/synthetic.jsonl
python -m benchmarks.run --suite quick --output results/quick
```

命令行入口 `contextscope` 与 `python -m contextscope` 等价。分析命令向标准输出写 JSON。回放命令向标准错误写表格。指定 `--output` 时，它在一个**新目录**中保存 `report.json`，重复运行时请改用新目录名。省略该选项时 JSON 进入标准输出。开发期的严格检查可另行安装 mypy 和 Black。

```bash
python -m mypy --strict contextscope benchmarks tests tools
python -m black --check contextscope benchmarks tests tools
python tools/check_release.py
```

## 1. 如何核验观测结果

[手工构造的轨迹](../../benchmarks/expected/synthetic.jsonl) 有一次重复来源的审查请求和一次携带用量快照的压缩。其唯一输入总和为 5,080，压缩前、压缩调用、恢复请求的未缓存输入分别为 100、50、200。它只用于核对记账逻辑。分析器中的 `observed` 表示按所给文件计量，输入来自合成文件时同样不能解释为真实用户数据。回放器会将该文件的自检标作 `synthetic_measured`。

| 输出位置 | 如何读 |
|---|---|
| `audit` | 主账本按响应 ID 去重，补充来源单列。检查缺失、重复、冲突与审查份额 |
| `compaction.curve` | P 为压缩前的普通候选，M 为压缩调用，R1 至 R4 为后续普通候选 |
| `compaction.complete` | 只保留能追踪至 R4 的窗口。与逐位置统计比较可识别样本流失 |
| `compaction.uncached_change` | 配对差取 R1 减 P。总和与典型变化可以反向 |
| `idle` | 相邻任务的时间分层。前置输入按 10 万 Token 分箱，最后一箱合并 30 万及以上 |
| `payload` | 分母为全部工具输出记录的解压后字节。含图和音频的记录只算一次；`image_dedup_byte_fraction` 为内存态 SHA-256 精确去重上限 |
| `capabilities` | 当前适配器声明的能力开关；不支持的维度（如 `--adapter generic` 下的压缩窗口与空闲时延）返回 `status: "unavailable"` |

## 2. 私有输入

输入可以是单个 JSONL、JSONL.ZST，或含有 `rollout-*.jsonl`、`rollout-*.jsonl.zst` 的目录。只读常规文件。目录模式下，`--before YYYY-MM-DD` 按 rollout 文件名中的创建日期做严格小于筛选。它不会截断日期之前开始、之后仍被修改的会话。文件在读取中变化、格式错误、行超限、压缩帧损坏均终止运行。未检测到的未知扩展事件不作为有效用量来源。

以下路径是占位符。批次导出需使用已存在的本地私有目录，位于输入树与代码仓库之外，支持硬链接，且目标文件尚不存在。没有持久化需求时直接运行 analyze 即可。

```bash
contextscope analyze --input <traces> --before 2027-01-01
contextscope analyze --adapter generic --input <generic-jsonl>
contextscope sanitize --input <traces> --sample-groups 1 --seed 17 --output <private>/sample.events.jsonl
contextscope privacy-check --input <private>/sample.events.jsonl
contextscope analyze --projected --input <private>/sample.events.jsonl
```

抽样先读取全批匿名事件，再按线程和父线程的连通分组抽取，避免拆散分支。未解析父节点按引用关联。没有线程标识时拒绝抽样。不能跨批次拼接匿名 ID。默认单行 64 MiB、单文件解压后 2 GiB，可用 `--line-mib`、`--file-mib` 调整。匿名事件和索引驻留内存，默认每批最多 200 万个事件。

只发布独立生成的合成数据。不要提交本地投影或重定向得到的 JSON。相对时间、次数、长度仍可能形成识别线索。`privacy-check` 检查投影的结构和取值范围，无法证明任意数据完全匿名。发布检查脚本依赖 Git，默认检查工作树中可提交文件。提交前运行 `python tools/check_release.py --staged` 检查实际索引，并人工复查差异。检查器不会自动提交、推送或配置钩子。

## 3. 回放与消融

```bash
python -m benchmarks.run --suite quick --details --output results/detail
python -m benchmarks.run --suite full --output results/full
python -m benchmarks.performance
```

快速套件覆盖四类场景，固定种子 17。完整套件按 [配置](../../benchmarks/scenarios/default.json) 扫描长度和种子，并逐项改变缓存折扣、失效规则、预测偏差、取回和摘要缓存域。短任务按自然终止长度去重。默认只输出汇总和每例统计，启用 `--details` 会额外保存逐动作计量，完整套件的内存开销会明显增加。性能命令默认测合成文件，预热一次、计时五次，额外单独统计 Python 分配峰值，不含全部原生内存。

- K 保留历史，F 使用固定阈值，P 按 Pi 的窗口预留和近期保留规则模拟，B 在 F 上加字节截断，S 比较未来几次请求的预期成本。M 是只在起点压缩一次的辅助分支。P 的规则快照见[协议第 3 节](BENCHMARK_DESIGN.md)，不运行外部 Agent。
- `summary.relative` 为等质量配对下 (S − F) / F 的中位数，负值代表 S 成本低。一起查看 eligible、coverage 和各策略的 feasible、complete。只有双方完成并满足全部事实需求时才计算差值。失败路径中已支付的请求仍计费。
- `cases[].payback` 比较 K 和 M 的共同可行前缀。检查首次、持续回本、右删失和失败原因。收益仅按模拟成本定义。
- 一个合成事实对应工具块尾部的一条证据。截断会丢失尾部，引用可以显式取回。摘要按容量保留最近的事实与引用。该实验刻意暴露尾部证据丢失的风险，不能外推到真实图像语义保真度或编程成功率。
- 字节数、模拟 Token、缓存存活与价格权重均为实验参数。回放没有访问真实推理服务。对照试验中的不同策略共享外生输入和相同的初始预热前缀。

当前架构定义与实验协议分别见 [架构设计](ARCHITECTURE.md) 与 [评测协议](BENCHMARK_DESIGN.md)。
