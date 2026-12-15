# Ask、Plan 分队列部署与 RabbitMQ 选型

## 本次变更

Ask 和 Plan 仍从 PostgreSQL 领取任务。默认的 Worker 在同一进程中为两条队列各运行一个消费循环。现在可以单独指定队列。例如 Ask 在高峰期排队时，可以单独增加 Ask 进程，把 Plan 进程数维持在模型服务允许的并发范围内。

在已配置 `GET_DATA_WEB_DATABASE_URL` 和模型设置的环境中，分别在两个终端启动以下命令。拆分部署时，每条启用的队列都要有对应的消费者，消费者也负责回收该队列的过期任务。

```powershell
python -m server.web.planning_worker --queue ask
```

```powershell
python -m server.web.planning_worker --queue plan
```

默认 `--queue both` 也适合单机部署。`--once` 至多处理一项工作。选择 `both` 时先检查 Plan，Plan 没有可处理工作时再检查 Ask。指定单条队列时只检查该队列。本次变更可使用现有数据库结构。

## 怎样判断哪条队列需要扩容

```powershell
python -m server.web.metrics --queues
```

结果在 `queues.by_queue.ask` 和 `queues.by_queue.plan`。可用已有的 `--since` 和 `--until` 调整领取记录的统计窗口，默认最近 24 小时。

| 字段 | 含义 |
| --- | --- |
| `queued` | 在报表快照时刻仍在排队的任务数，包含早于统计窗口入队的任务 |
| `oldest_known_age_ms`、`unknown_age` | 当前队列中已知最长等待毫秒数，以及缺少有效入队时间的数量。无可测记录时最长等待为 `null` |
| `claim_wait_ms.p95` | 在窗口内被领取的任务，从该次入队到领取的等待时间 P95，单位毫秒。无有效样本时为 `null` |
| `claim_wait_ms.observed`、`unknown` | 可计算等待的领取次数，以及领取时间已知但无法确定等待时长的次数 |

积压对应 `backlog_as_of` 的数据库快照，历史窗口按领取时间左闭右开。Ask 以创建到领取为一次等待，旧记录若缺领取时间，无法归入历史窗口。Plan 以每次领取前最近一次进入 `QUEUED` 为起点，批准或恢复后重新排队会单独计时。人工等待和模型执行时间均排除在队列等待之外。

如果 Ask 的积压持续增加、最老任务越等越久，且模型端还有并发余量，优先增加 Ask 消费者。如果队列等待很短，用户仍需很久才看到第一段文字，可以结合调用链里的模型派发时间和浏览器收到首个 SSE 内容事件的时间，定位领取之后的延迟。

## 已实现的 RabbitMQ 异步归档

点击 **归档本版制品** 后，API 把任务写入 PostgreSQL，返回 HTTP 202 和 `id`。同一版本有正在排队或执行的任务时，重复提交会返回同一个 ID。Worker 在后台生成、归档和校验两个文件。打开目录会读出该版本的最近任务，页面会轮询未完成任务，完成后刷新文件和调用链。直接下载也支持之前的已批准版本。

### 部署

部署时安装 Web 依赖，使用现有 `GET_DATA_WEB_DATABASE_URL` 运行迁移，再更新 API 和前端。选择 MinIO 的环境安装 `.[web,minio]`，归档消费者和 API 使用同一套 MinIO 配置。

```powershell
python -m pip install -e ".[web]"
python -m alembic -c alembic-web.ini upgrade head
```

为发布进程和消费进程设置 `GET_DATA_WEB_RABBITMQ_URL`，例如 `amqps://archive-user:<password>@broker.example.org/archive`。使用独立 vhost，URL 中的特殊字符按百分号编码。账号需具备队列声明、发布和消费权限。API 只通过 PostgreSQL 接受任务。

**推荐：统一 publish + 分业务 consume。** 公共投递逻辑在 `server.web.task_dispatch`；一个发布进程轮询生成与归档的 outbox，消费者仍按业务拆开。

```powershell
# 一个进程把「待生成 / 待归档」投到各自队列（可加 --kinds generation 或 archive）
python -m server.web.dispatch_worker publish

python -m server.web.archive_worker consume
```

RabbitMQ 或 Worker 暂未运行时，已受理的任务保留在库中，页面显示排队。发布和消费恢复后自动继续。命令均支持 `--once`，用于至多处理一轮 / 一条消息后退出。接口由原来的同步制品目录响应改为任务响应，使用旧版 API 的调用方需要按任务 ID 查询，终态后再读取目录。

过渡期仍可用单队列入口：`python -m server.web.archive_worker publish`（与统一 publish 共用同一套 `publish_one`，勿与 `dispatch_worker` 对同一 kind 双开以免空转争抢）。

### 生成（Generation）Outbox（阶段 1）

与归档同一套投递语义：`generation_jobs.published_at` 兼任 Outbox；队列为 `get_data.generation.v1` / `.dead`。消息体仅为 `kind=generation`、`job_id`、`attempt`，不含源码。

- `GET_DATA_WEB_TASK_DISPATCH=poll`（默认）：行为与今日一致，`python -m server.web.generation_worker` 或显式 `poll`
- `GET_DATA_WEB_TASK_DISPATCH=outbox`：省略角色时默认 `consume`；需另起发布进程（推荐统一 publish）

```powershell
$env:GET_DATA_WEB_TASK_DISPATCH = "outbox"
python -m server.web.dispatch_worker publish
python -m server.web.generation_worker consume
```

仍可用 `python -m server.web.generation_worker poll` 一键回退为库内 `SKIP LOCKED` 领取；单队列 `generation_worker publish` 仅作过渡。

### 消息确认和失败处理

1. 在迁移 `0013_archive_jobs` 中，任务行同时记录待投递状态（Transactional Outbox）。API 在同一事务中提交幂等回执和任务。消息正文只有任务 ID 和尝试序号，请求号通过 AMQP correlation ID 传递。
2. 发布进程使用持久队列、持久消息和 publisher confirms。启用 mandatory 路由并处理不可路由的退回，确认消息已路由且得到 broker 确认后才标记为已投递。进程崩溃时可能重复发布。[RabbitMQ 发布确认与消费确认](https://www.rabbitmq.com/docs/confirms)
3. 归档 Worker 校验任务归属、审批和方案版本，按运行、方案版本、文件类型复用已有制品。对 MinIO 写入及读回做完整性校验，提交归档记录后才手动 ACK。同一操作重复投递时可返回已验证的结果。[RabbitMQ 消费者与重投递](https://www.rabbitmq.com/docs/consumers)
4. 临时存储故障分别延迟 5 秒、30 秒重试，最多执行三次。摘要不符、账号停用或重试耗尽会记录失败码并拒绝消息，RabbitMQ 将其路由到死信队列。工作台可查看失败原因，在处理原因后手动重新归档。[RabbitMQ 死信交换器](https://www.rabbitmq.com/docs/dlx)

## Ask 和 Plan 后续选型

**第二阶段再考虑 Ask 和 Plan 的任务派发。** 如果需要跨机器路由或降低 PostgreSQL 空闲轮询，可逐条迁移。每条消息唤醒一个已经持久化的 Ask 轮次或 Plan 阶段，消费者按数据库状态领取并检查授权。等待人工选择时保存检查点并释放消费者，用户确认后派发下一个阶段。已送到模型但结果未知的调用必须沿用现有的不确定状态处理，避免因消息重投递导致重复扣费。

PostgreSQL 保存会话、审批、模型用量和任务状态。Redis 缓存上下文和记忆，MinIO 存储文件内容，浏览器通过 SSE 接收对话增量和断线续传。当前 RabbitMQ 接入范围为已批准方案的显式文件归档。

## 验证记录

Ask/Plan 分队列阶段在本机 PostgreSQL 16.2 和 Redis 7.4 上运行完整 Python 测试，592 项通过。用例通过实际 Worker 命令和数据库验证单队列消费、默认单次领取顺序、空队列、Plan 再入队以及统计窗口边界。

异步归档回归使用真实 PostgreSQL、Pika 通道替身和受控对象存储。覆盖任务受理、丢失发布确认后的重复投递、归档事务回滚、账号停用、重试耗尽和校验失败。Python 测试 590 项通过，3 项需要独立 Redis 的测试跳过。前端构建和 20 项测试通过，包括桌面提交和移动端从目录恢复任务，两个场景均核对最终文件摘要。此次按代码交付，真实 RabbitMQ 部署联调留待启用时进行。
