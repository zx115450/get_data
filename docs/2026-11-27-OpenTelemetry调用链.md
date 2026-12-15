# 用 OpenTelemetry 查看造数调用链

2026-11-27。桌面任务过去已有工具事件和进度日志。本次接入 OpenTelemetry Python SDK，为同一次运行生成 Trace ID，为每个阶段、模型请求和工具执行生成 Span ID，并记录父调用、起止时间和状态。SDK 使用本机文件导出器，按任务目录写入 `call_chain.jsonl`，无需启动额外服务。[OpenTelemetry Python 埋点文档](https://opentelemetry.io/docs/languages/python/instrumentation/)

## 查看一次运行

已有源码环境可在仓库根目录运行 `python setup.py --deps-only` 更新依赖。以下命令使用项目虚拟环境。桌面后台在启动任务时自动绑定 `jobs/<job_id>`。命令行运行 `gen` 时可自行指定记录目录。

```powershell
python main.py gen --problem problems/example --out tmp/demo-cases --zip tmp/demo.zip --trace-dir tmp/demo-trace --quiet
python main.py trace-job tmp/demo-trace
python main.py trace-job tmp/demo-trace --errors-only
python main.py trace-job tmp/demo-trace --json
```

读取桌面任务时，将 `tmp/demo-trace` 换为实际任务目录或 `call_chain.jsonl` 文件。树中每行给出操作、状态和毫秒耗时。用 `--errors-only` 可以看失败调用及其上层阶段。JSON 输出提供完整标识和纳秒时间，可与同目录 `agent_trace.jsonl` 的事件关联。启用前已有的任务可继续用 `analyze-traces` 汇总旧事件。

## 可以定位的问题

| 现象 | 从调用树查看 |
| --- | --- |
| 模型响应慢，或一次请求失败后恢复 | `agent.model` 标记 Agent 步骤。在其下查看各次 `llm.request` 的 `attempt`、耗时和状态。一次尝试对应项目对 SDK 的一次调用，其中可能包含 SDK 内部的 HTTP 重试。 |
| 生成器或校验器写入后反复自检 | `agent.tool` 按工具名和步骤标识真实执行，`auto` 标明系统触发的自检。`job.verify` 区分快速和完整检查，`job.repair` 给出修复方式和轮次。 |
| Agent 提前结束或重复读取文件 | 执行规则拒绝的工具请求记作 `agent.tool_rejected`，并关联同一步骤的旧事件，即使任务后来成功也可在失败筛选中查看。 |
| 大部分测例成功，个别组很慢或失败 | `batch.generate` 汇总成功、失败、复用组数。每个实际执行的 `batch.case` 带文件编号，耗时包含该组重试，已复用的组只计入汇总。 |
| 同题重新运行，或中途查看 | 同目录的多次运行追加成独立的 Trace。每个调用结束时写一行。正在执行的父调用要到结束后才出现，查看器会标出暂缺的父记录和未写完的末行。 |

并行写工具和批量造数在线程提交时复制当前上下文，使并发子任务保留各自的父调用。并行工具的旧事件按原顺序写回，并保留实际执行的工具 Span ID。新增的链路文件只记录操作元数据，提示词、题面、源码、工具输出和异常正文均不写入该文件。原有进度、错误详情和 `analyze-traces` 仍可用于查阅业务结果。

## 验证

内置求和题通过真实 CLI 生成 30 组。报告包含一个 `cli.gen`、一个 `batch.generate` 和 30 个 `batch.case`，全部父子关系及文件编号均已核对。ZIP 的 60 个成员通过 CRC 检查，逐份输入重新求和与答案一致。另一份 15 组的测试题故意让校验器拒绝第 5 组，CLI 返回失败，`--errors-only` 只显示第 5 组及其批次、CLI 两级父调用。

桌面测试通过实际任务提交入口同时启动两个 worker，模拟一个任务成功复用、一个抛出异常，检查目录隔离、状态和 ID。Agent 测试使用模拟模型响应，覆盖并行工具、请求重试、自动自检和失败结束。本机使用 Python 3.14 和 OpenTelemetry SDK 1.45.2。Windows 桌面目录包已用 PyInstaller 构建并核对 SDK 模块和包元数据。

本轮项目回归有 409 项通过、2 条警告。当前虚拟环境缺少可选 Web 依赖，PostgreSQL 集成模块跳过。
