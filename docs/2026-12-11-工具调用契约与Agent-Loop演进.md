# 工具调用契约与 Agent Loop 演进方案

| 项目 | 内容 |
| --- | --- |
| 文档版本 | V0.1 |
| 编写日期 | 2026-12-11 |
| 对应项目 | get_data |
| 关联文档 | [企业架构差距与演进路线](2026-12-11-企业架构差距与演进路线.md)、[技术架构与实施方案](对话式造数据平台-技术架构与实施方案.md) |
| 目标 | 说明从「文本 purpose + 前端映射 API」演进到「统一 Tool schema + 可选 Agent Loop」可优化什么、怎么落地、边界在哪 |
| 非目标 | 不规定必须引入 LangChain 等具体框架；不替代 Postgres 状态机与人工阶段确认 |

## 1. 结论摘要

当前 Ask 路径**刻意不用 Function Calling**：模型在正文后输出 `purpose` 选项块，前端（或自动接上逻辑）再映射到 HTTP API。这样兼容性好、门禁清晰，但存在三处摩擦：

1. **工具契约分散**：同一业务能力同时存在于提示词、`schemas.ChoicesBlock`、前端 `emit`、后端路由
2. **参数校验靠约定**：选项 JSON 写错或字段过长时，失败点在解析/门禁/API 各层，体验不一致
3. **多步靠人工往返**：查资料 → 改说明 → 再确认往往需要多轮 Ask + 点按钮

演进方向是引入**服务端统一 Tool 契约**（schema、校验、超时、重试、审计），并在受控范围内允许 **Agent Loop**（同一次 Ask 回合内多步 tool 调用），同时：

- Postgres 仍是业务真相
- 危险动作仍可要求人工确认或二次门禁
- 不支持 tools 的模型网关保留 `purpose` 降级

## 2. 现状架构（基线）

### 2.1 调用链

```text
用户提问
  → ask_intent（规则意图）
  → 拼 prompt（含 intent_hint，偶发 packs）
  → 模型流式输出正文 + <|ask_choices|> JSON
  → apply_intent 门禁（可删/改 start、resume）
  → 前端按 purpose 映射：
       clarify/plan → 填输入框，下一轮 Ask
       start/resume/写资料 → HTTP API → 写库 / 入队 Worker
```

### 2.2 现状优点

- 多数 OpenAI 兼容网关只需 Chat Completions，不依赖 `tools`
- 服务端可用规则否决危险按钮（资料不齐不开跑）
- 与「每阶段确认」（ADR-04）一致：真正推进依赖显式 API，而非模型擅自 tool

### 2.3 现状痛点

| 痛点 | 表现 |
| --- | --- |
| 契约重复 | 改一个动作要动提示词、`purpose` 枚举、前端分支、API |
| 校验分散 | 模型侧无强 schema；前端/后端各自校验 |
| 重试语义不清 | 流式中断、选项解析失败、API 409，用户需手动重说 |
| 多步成本高 | 「列出数据包 → 解释差异 → 建议改输入说明 → 写入」常要 3～4 轮对话 |
| 可观测弱 | 难回答「这一轮建议了哪些动作、哪个被门禁掉、哪个 API 成功」 |

## 3. 目标能力

### 3.1 统一 Tool schema

每个可执行能力登记为一张契约，例如：

```json
{
  "name": "list_conversation_packs",
  "description": "列出本会话成功的 data.zip 版本",
  "parameters": {
    "type": "object",
    "properties": {},
    "additionalProperties": false
  },
  "side_effect": "read",
  "timeout_ms": 5000,
  "retry": { "max": 2, "retryable": ["TIMEOUT", "DB_UNAVAILABLE"] },
  "confirm": "none"
}
```

| 字段 | 含义 |
| --- | --- |
| `name` | 稳定工具名（版本化时可加 `v1` 后缀） |
| `parameters` | JSON Schema，入参校验唯一入口 |
| `side_effect` | `read` / `write` / `enqueue`，决定是否允许进自动 Loop |
| `timeout_ms` | 单次执行上限 |
| `retry` | 可重试错误码与次数 |
| `confirm` | `none` / `soft`（仍出按钮）/ `hard`（必须用户确认才执行） |

首批建议入库的工具（与现网能力对齐，不发明新业务）：

| Tool | 对应现状 | side_effect | confirm |
| --- | --- | --- | --- |
| `list_conversation_packs` | `list_packs` + `conversation_packs` | read | none |
| `get_stage_status` | `status` + `stage` 索引 | read | none |
| `patch_materials` | `statement` / `input_description` / … | write | soft 或 hard |
| `enqueue_plan` | `purpose=start` | enqueue | hard |
| `enqueue_generation_stage` | `purpose=resume` | enqueue | hard |
| `explain_generation_failure` | `explain_error` + 读 job 报告 | read | none |

**禁止**把「任意 SQL / 任意 shell / 读密钥」做成 Tool。

### 3.2 参数校验、重试、超时

统一由 **Tool Runtime**（可先做薄模块，不必上完整框架）执行：

```text
模型或规则提出 tool_call
  → Schema 校验（失败则返回结构化错误给模型或用户）
  → 鉴权与对象权限（owner_id / conversation_id）
  → 超时控制
  → 执行 Python 门面（内部仍调现有 service / SQL）
  → 按错误码决定重试或结束
  → 写审计 / 用量旁路（可选）
  → 返回 ToolResult（给模型下一跳或直接渲染）
```

原则：

1. **校验只在一处**：Runtime 通过前，业务函数可假设入参合法
2. **重试只对幂等或明确可重试码**：`enqueue_*` 必须带幂等键，禁止盲目重放
3. **超时与 Ask 流式超时分开配置**：读类短、入队长（入队本身应快，真正打包在 Worker）

### 3.3 多步推理：从「多轮按钮」到「受控 Loop」

#### 现状：一轮 Ask → 按钮 → 下一轮

适合：需要用户看清文案再授权的动作（开规划、改题面定稿）。

#### 目标：同回合 Agent Loop（少几次手动往返）

适合：只读编排与轻量写操作，例如：

```text
用户：这个会话数据包有哪些？和最新输入说明冲突吗？
  Loop:
    1. list_conversation_packs
    2. get_stage_status / 读资料摘要
    3. 模型综合回答
  （若需改说明）→ soft confirm 出 patch_materials 按钮
```

Loop 约束（必须写死）：

| 约束 | 建议默认 |
| --- | --- |
| 最大步数 | 4～6 |
| 最大读工具次数 | 4 |
| 自动执行 | 仅 `side_effect=read` 且 `confirm=none` |
| `write` / `enqueue` | 默认停在「建议 + 按钮」，除非产品显式打开自动写入 |
| 预算 | 继承本轮 Ask 的 token / 费用上限，超限结束 Loop |

## 4. 目标形态（逻辑）

```text
                    ┌─────────────────────────┐
                    │ Tool Registry（契约）      │
                    │ schema / 权限 / 确认策略   │
                    └────────────┬────────────┘
                                 │
Ask Worker ──► Model Adapter ────┤
              （FC 或 choices 降级）│
                                 ▼
                    ┌─────────────────────────┐
                    │ Tool Runtime              │
                    │ 校验 · 超时 · 重试 · 审计  │
                    └────────────┬────────────┘
                                 │
                    ┌────────────▼────────────┐
                    │ 现有业务门面               │
                    │ generation / workspace /  │
                    │ workflow enqueue …        │
                    └────────────┬────────────┘
                                 │
                                 ▼
                           PostgreSQL
```

两种模型适配（可并存）：

1. **Native FC**：`tools=[...]`，模型产出 `tool_calls`
2. **Choices 降级**：仍输出 `purpose`，由适配器翻译成同名 Tool（或仅渲染按钮，不进 Loop）

前端长期仍消费「可见按钮 + SSE 正文」；是否显示「本轮调用了哪些只读工具」可作为调试/高级面板后续加。

## 5. 与现有模块的映射

| 现有 | 演进后 |
| --- | --- |
| `ask_intent` | 继续做确定性 hint；可额外给出 `suggested_tools` |
| `ask_prompt` + `purpose` | 降级通道与人工确认 UI 的文案来源之一 |
| `apply_intent` | 上升为「enqueue / write 类 Tool 的授权策略」 |
| `ChatPanel` purpose 分支 | 逐渐变为「渲染 Tool 建议 / 确认卡」，少写死业务映射 |
| `provider_client` | 仍管出口；FC 参数也走同一 transport |
| Plan / Generation Worker | **不**被 Agent Loop 替代；Tool 只负责入队 |

## 6. 分阶段落地

### 阶段 0：契约抽出（0.5～1 天）

- 用文档/代码常量列出上表 Tool 与 JSON Schema
- 不改运行时；对照现网 API 做一对一映射表

### 阶段 1：只读 Tool Runtime（建议首刀）

- 实现 `list_conversation_packs`、`get_stage_status`
- Ask 在 `list_packs` / `status` 意图下：**服务端先执行只读 Tool**，把结果注入 payload（已有 packs 注入可视为雏形），再调模型总结
- 验收：用户问「有哪些数据包版本」时，列表来自 Runtime，模型不编造版本号

### 阶段 2：写/入队 Tool + 确认策略

- `patch_materials`、`enqueue_*` 走 Runtime
- 默认 `confirm=hard` 或 `soft`，UI 仍要点一次
- 前端减少 purpose 硬编码，改为渲染「待确认的 tool 建议」

### 阶段 3：受控 Agent Loop

- 同回合允许多次只读 Tool
- 开关：`GET_DATA_WEB_ASK_TOOL_LOOP=off|read_only|full`
- 指标：平均 Ask 轮次、Loop 步数、门禁拒绝次数、Tool 超时/重试率

### 阶段 4：可选接入通用框架

仅当 Runtime 稳定后，再评估用框架做「适配器/重试/追踪」：

- 框架**不得**拥有业务状态
- 框架**不得**绕过 `confirm` 与 `apply_intent` 等价策略
- 保持 choices 降级

## 7. 风险与对策

| 风险 | 对策 |
| --- | --- |
| 模型乱调 enqueue 造成重复任务 | 硬确认 + 幂等键；Loop 默认禁止自动 enqueue |
| 与 digest / 预览不一致 | 只读 Tool 结果纳入 authorized digest；写操作不在预览阶段执行 |
| 网关不支持 FC | Choices 降级；只读路径可「服务端预执行」不依赖 FC |
| 引入框架后双运行时 | 阶段 1～3 自研薄 Runtime；框架可选且可卸载 |
| 违反 ADR-04 自动跑穿阶段 | `enqueue_*` 永不在无确认 Loop 中自动执行 |

## 8. 验收标准

1. 至少 2 个只读 Tool 经统一 Schema 校验与超时策略执行，Ask 回答可追溯到 ToolResult
2. 写/入队类 Tool 在默认配置下必须经过与现网同等或更严的确认
3. `ASK_TOOL_LOOP=off` 时行为与今日「purpose + HTTP」兼容（可回归）
4. 不支持 tools 的个人网关仍能完成 Ask 主路径
5. 任意 Tool 审计日志不含 API Key、完整标程源码可配置脱敏

## 9. 工作量粗估

| 阶段 | 粗估 |
| --- | --- |
| 阶段 0 契约 | 0.5～1 人日 |
| 阶段 1 只读 Runtime | 2～4 人日 |
| 阶段 2 写/入队 + 确认 UI | 3～5 人日 |
| 阶段 3 受控 Loop | 3～5 人日 |
| 阶段 4 可选框架适配 | 1～3 人日（视选型） |

## 10. 建议的下一步

1. 评审本方案与 ADR-04、步骤 B（模型网关）、步骤 D（注册表）的边界
2. 先做 **阶段 1：只读 Tool**，把现有 `list_packs` 注入升级为正式 Runtime 调用
3. 再决定是否对 `patch_materials` 开放 soft 自动写入
4. Agent Loop 与通用框架放在只读路径跑稳之后

本文是演进方案，不代表代码已合并；落地以 Tool 契约测试、Ask 回归与门禁用例为准。
