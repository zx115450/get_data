# 对话式造数据平台：工作台、流程演练与真实方案规划

依据[开发需求文档](对话式造数据平台-开发需求文档.md)和[技术架构与实施方案](对话式造数据平台-技术架构与实施方案.md)，现有代码覆盖独立 Web API、身份与题目资料、持久化逐阶段确认，以及 Vue 3 + TypeScript + Element Plus 工作台。旧 CLI、`server.app` 及其存量目录不改行为；桌面 GUI 已移除。

**演练不是造数成功。** `/preview-runs` 必须显式同意演练，完全不依赖模型凭证；工作进程只消费 `execution_mode=preview`。已有 `/runs` 接口创建的记录是 `record_only`，保持历史数据，但不会被任何 Worker 消费。演练结束是 `PREVIEW_DONE`：实际生成 **0** 组文件，不验证标程、生成器、Validator 或 Checker，不发布产物。未来接入真实生成时，必须重新取得含数据发送范围与资源预算的授权，不得把演练记录转换成真实运行。

## 演练路径

1. 登录，在工作台新建会话和资料；补充自然语言留言。留言只保存，不改变运行参数。
2. 填写目标并明确提交演练，记录固定的题目资料版本。Worker 产生数字、单选、多选和文本问题，保存后释放执行槽位。
3. 用户回答只允许继续 S1，不等于批准 S2。S1 摘要、S2 方案、S4 自检结果、S5 候选结果分别取得下一阶段的批准；S3 是方案授权门，不跑额外任务。
4. 在方案批准卡上可改各覆盖类型数量，保存原因后形成新版本、显示分配对照，旧卡失效。编辑题目资料则形成资料新版本，当前运行仍绑定旧版；如需用新资料，先结束当前运行，再新建。
5. 刷新或重启后可恢复等待、阶段、计划和决定历史。暂停等待时保留原卡；运行中请求暂停／取消只受理，Worker 在安全边界确认。失联的演练尝试标记中断，显式继续时核对前置版本、授权及检查点。迟到结果不能覆盖新尝试或取消状态。

本批调度使用 PostgreSQL 队列和行锁，Worker 独立启动，通过尝试序号、租约随机值和依赖摘要限制结果写入。尚未接入 Celery／Redis、真实生成适配或隔离执行管理；演练无外部执行进程，因此其过期处置规则不能用于真实标程。单阶段尝试最多 5 次，单运行最多 20 个方案版本。

## Ask 对话与 Plan

浏览器工作台左侧放置题面、资料编辑和运行进度，右侧提供 Ask 讨论与 Plan 规划。Ask 逐段显示正文，完整回复可以附带澄清答案或备选规划方向。点选答案后可以补充文字，采用规划方向后可以编辑目标。提交目标后，Plan 展示澄清卡、生成中的数量分配和正式审批卡。线上模型由独立规划 Worker 访问。[界面、部署与验证记录](2026-11-27-Web工作台Ask-Plan.md)

## 真实方案规划（可选）

真实规划使用独立模式 `planning`，支持 **15–200 组、普通非交互题**。用户创建时确认资料范围，S1 澄清后再次批准 S2。Worker 随后使用本次确认的个人兼容服务或平台默认模型。模型输入包含题面、输入输出说明、造数目标与本次澄清答案，合计最多 64 KiB（含固定提示）。[账号与模型配置](2026-11-27-Web账号与模型用量.md)

每个真实规划运行至多允许一个出站请求。调用前先持久化预留，再在锁内登记发送；SDK 不重试，失联后标记结果和费用未知，不重发。供应商返回时记录输入／输出 token 数，缺失则显示未知。暂停请求若碰到已预留的调用会被拒绝；可请求取消，但不能撤回已经发送的内容或费用。真实 Worker 仍仅用于受控联调，全局／用户累计预算尚未接入。

模型草案经过类型、文件数、覆盖分配、引用和现有 `validate_range_json` 校验。若输入歧义或草案不合法，不产出可接受方案，界面给出补充提示或错误。逐字引用只证明文字来自已提交资料，**不保证约束解释或生成结果正确**。审阅时可调整各类分配，但不允许改变原总数、删掉必需覆盖或减少到无法安排已列边界；修订后需要重新批准。接受后状态为 `PLAN_READY`，用户可下载 `range.json` 或导出在本机使用的生成工具包。

用户在 **模型设置** 中保存个人配置后，已启动的 `python -m server.web.planning_worker` 即可处理该用户的请求。需要提供平台默认模型时，用 `python -m server.web.operator add-analysis-config --provider openai --model <可用模型> --max-calls 1` 登记，并仅向 Worker 注入 `GET_DATA_WEB_PLANNING_API_KEY`。

## 用已批准的方案在本机生成数据

1. 在 `PLAN_READY` 的运行中点击「下载本地生成工具包」。包内的题面、标程和分配数量对应这次批准的版本。可先打开 ZIP 查看 `README.txt`、`std.py` 或 `std.cpp` 和 `plan.json`。
2. 在安装了本项目的可信电脑上准备本题的单文件生成器和输入校验器。支持 Python 和 C++17，C++ 需要 `g++`。运行包内标程和这两个程序使用当前用户权限，此步骤无需模型密钥。将以下命令中的文件名替换为实际路径，输出目录须为新目录。

```powershell
python main.py gen-kit --kit generation-kit.zip --generator gen.py --validator validate.py --out result
```

3. 生成器从当前目录读取 `range.json`，按 `--seed I --type TYPE --index I --count N` 向标准输出写一组输入。索引和种子从 0 开始。程序按批准的数量分配 `small`、`boundary`、`random`、`stress`，并通过环境变量 `GET_DATA_CATEGORY` 提供当前分类。边界组的 `--type` 取自 `edge_cases`，按列表顺序轮换；其他组使用分类名。
4. 校验器从标准输入读取该组数据，以退出码 0 表示接受。随后用相同输入运行标程，将标准输出作为答案。构建、超时或逐组执行失败会终止本次交付。全部完成后，新目录中会同时出现 `data.zip` 和 `report.json`。

报告列出运行和修订号、每组实际输入输出的字节数与 SHA256、重复输入对应的首个文件号，以及生成器收到的类别和边界名。校验器定义了实际检查的约束，答案来自随包标程。可用样例或独立解法另行核对答案。本机运行结果保存在本机，工作台仍显示该方案的审批状态。

## 本地准备（可延后）

使用单独的 PostgreSQL 15+ **开发库**，不要使用生产数据库。下面在仓库根目录、已激活的 Python 虚拟环境中执行：

```powershell
python -m pip install -e ".[dev,web]"
$env:GET_DATA_WEB_DATABASE_URL = "postgresql+psycopg://<用户>:<密码>@127.0.0.1:5432/<开发库>"
$env:GET_DATA_WEB_ORIGIN = "http://127.0.0.1:5173"
$env:GET_DATA_WEB_SECURE_COOKIE = "false"
python -m alembic -c alembic-web.ini upgrade head
python -m server.web.operator create-user author01
python -m uvicorn server.web.app:create_app --factory --host 127.0.0.1 --port 8001 --no-proxy-headers
```

用另一个终端在同一数据库环境下启动 `python -m server.web.preview_worker`（`--once` 只处理至多一个任务）；前端终端运行 `npm --prefix frontend install` 和 `npm --prefix frontend run dev`。浏览器打开 `http://127.0.0.1:5173`。Vite 同源代理 `/api/v1` 到 `127.0.0.1:8001`，因此 Web API 的 Origin 要匹配浏览器地址，而不是上游端口。若只通过 HTTP 客户端直接联调，可以将 Origin 改为 `http://127.0.0.1:8001` 并在写请求发送相同的 Origin。

在 Bash 中将 `$env:名称 = "值"` 换为 `export 名称="值"`。连接串中需要转义的字符先做 URL 编码。Web 配置只读取 `GET_DATA_WEB_` 环境变量，不读取旧 `.env` 模型凭证。`create-user` 交互读取密码，不接收明文密码参数。`add-analysis-config` 用于登记真实规划或旧记录的模型配置；演练不需要此命令。

`GET_DATA_WEB_SECURE_COOKIE` 默认开启并要求 HTTPS Origin；关闭仅限回环 HTTP 联调。不要在公网启动开发服务或一同公开旧 `server.app`。正式使用前还需验证权限、运维、限流和 Linux 执行隔离。

## 主要接口

业务路径以 `/api/v1` 开头；契约在 `GET /openapi.json`，不加载第三方调试页面脚本。

| 操作 | 接口 | 注意事项 |
| --- | --- | --- |
| 登录／会话 | `POST /auth/login`、`GET /auth/me`、`POST /auth/logout` | 登录返回 HttpOnly Cookie 和 CSRF Token。 |
| 个人模型 | `GET/POST /me/model-config`、`POST /me/model-config/models` | 读取当前账号的配置、获取模型列表或保存选定模型。读取结果包含地址与模型 ID。 |
| 用量 | `GET /me/usage`、`GET /admin/usage` | 用户按模型和工作流查看用量，管理员分页查看各账号累计数。 |
| 账号管理 | `POST /admin/users`、`POST /admin/users/{id}/status` | 管理员创建、启用或停用普通账号。停用会撤销该账号的已有会话。 |
| 题目资料 | `POST /problems`、`POST /problems/{id}/revisions` | 修订提交 `expected_version` 与完整 `materials`，不会覆盖旧版。 |
| 会话与消息 | `POST /conversations`、`GET/POST /conversations/{id}/messages`、`GET /conversations/{id}/message-window` | 工作台通过 `message-window` 读取最近消息，用 `before=<seq>` 向前翻页。原消息接口继续支持 `after=<seq>`。 |
| 工作区上下文 | `GET/POST /conversations/{id}/revisions/{revision}/context`、`POST /conversations/{id}/ask/context-preview` | 编辑本会话当前题面版本的便笺，按需查阅旧版。Ask 提交前可预览选中的便笺、资料及预算内的完整问答。[使用与升级说明](2026-11-27-Web工作区上下文.md) |
| Ask 对话 | `POST /conversations/{id}/ask`、`GET /conversations/{id}/ask/latest`、`GET /conversations/{id}/ask/{turn_id}/stream` | 发送时绑定题目和模型配置版本。新版流使用 `after=<正文码点数>` 续传，同一对话同时处理一轮。 |
| 创建演练 | `POST /conversations/{id}/preview-runs` | `input_revision`、`goal`、`acknowledge_preview: true`。同一会话最多一个活动运行。 |
| 创建真实规划 | `GET /planning-config`、`POST /conversations/{id}/planning-runs` | 固定输入、模型与发送范围版本，提交 `acknowledge_external_model: true`；不替代 S1 → S2 授权。 |
| 导出已审阅方案 | `GET /runs/{id}/range.json` | 仅运行所有者且状态为 `PLAN_READY` 时可下载。 |
| 导出本地生成工具包 | `GET /runs/{id}/generation-kit.zip` | 同样要求所有者和已批准的真实方案，包含本次运行绑定的标程。 |
| 运行快照 | `GET /runs/{id}/workflow` | 状态、阶段、计划版本、决定、尝试和规划用量。 |
| 回答与批准 | `POST /runs/{id}/decisions/{decision_id}` | 带当前 `expected_version` 和卡片 `fingerprint`。动作是 `answer`、`approve`、`revise_plan` 或 `reject`。 |
| 运行控制 | `POST /runs/{id}/pause`、`/resume`、`/cancel` | 携带 `expected_version`，以最新快照为准。 |
| 事件回读 | `GET /runs/{id}/events?after=<seq>`、`GET /runs/{id}/events/stream?after=<seq>` | 同源 SSE 用 `Last-Event-ID` 续读；存在间隙则返回 `snapshot_required`，前端重新拉取快照。 |

- 写操作须带准确的 `Origin`；除登录外，还须带 Cookie 和 `X-CSRF-Token`。业务写操作须带 `Idempotency-Key`：同键同请求返回原结果，同键不同内容返回 409。状态以最新快照为准。
- 请求体上限 2 MiB，资料和消息字段另有长度限制。管理端显示账号和用量，题面、对话、个人凭证和运行按所有者隔离。首个管理员的创建及密码重置可通过本地运维命令完成。

## 验证与迁移

- `python -m pytest tests/test_web_contracts.py tests/test_web_workflow.py` 可在没有 PostgreSQL 时验证输入、状态机、分配、审批顺序与事件恢复协议；这不是数据库或浏览器验收。
- 安装 Web extra 并设置 `GET_DATA_WEB_TEST_DATABASE_URL` 指向**专用 PostgreSQL 测试库**，运行 `python -m pytest tests/test_web_postgres.py -rs`。会创建和删除随机命名的测试 schema，覆盖权限、并发、重启保留等待、修订与过期租约。不要用 SQLite 替代行锁测试。
- `npm --prefix frontend run build` 包含 Vue 类型检查和 Vite 构建。
- `python -m alembic -c alembic-web.ini upgrade head --sql` 可离线预览 DDL。迁移不接管旧 `jobs/` 或 `problems/`。初始迁移的 downgrade 会删除 Web 表；存在演练数据时，第二次迁移拒绝回滚。已有数据优先备份并向前迁移。
