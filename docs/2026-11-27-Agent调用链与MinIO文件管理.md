# 工作台调用链与 MinIO 文件管理

此次改动覆盖 Web Ask、方案审批与派发、已批准文件归档，以及用户在本机执行下载的工具包。用户可以回答两个问题：这次请求停在哪一步，以及今天下载的文件是否仍是首次归档的那一份。

## 从一轮请求查到逐组执行

在右侧对话的 Ask 回复下展开 **查看调用链**，可查看提交请求号、Worker 领取时间、模型派发状态，以及供应商返回的 token 用量。仍在处理或失败的 Ask 也可以按轮次打开。进入左侧 **运行进度** 展开调用链，可查看阶段尝试、等待用户的审批、模型派发和已归档文件。面板按需加载，长任务可手动刷新。

从 Ask 点击 **采用所选方向** 或 **采用为规划目标** 时，规划草稿会标出来源回复。提交时服务端核对助手消息属于本人、本会话和同一版题面。用户仍可编辑目标或移除关联。展开运行调用链中的 **回看来源 Ask 回复**，可以按需读取原回复、可选方向和它独立的调用链。直接创建的任务和升级前的历史任务保留原有行为。

| 要定位的问题 | 证据 |
| --- | --- |
| 用户点了两次提交，是否执行了两遍？ | 幂等重试保留第一次提交的请求号。HTTP 响应各有自己的 `X-Request-ID`。 |
| 等待来自模型还是审批？ | `stage.attempt`、审批、`model.reservation` 和 `model.call` 各有状态。已有派发记录才展示模型调用。 |
| 取消时模型是否已经结束？ | 派发后遇到中断且无法确认结果时显示 `UNKNOWN`。结束时刻及未报告的用量保留为空。 |
| 哪个请求写入了文件？ | `artifact.archive` 关联首次归档的请求号、起止时间、方案版本、存储后端、大小及 SHA-256。 |

Web 调用链用数据库里已提交的任务、租约、决策和派发记录重建，API 和 Worker 分进程或重启后仍可读取。每轮 Ask、每个 Run 都有稳定的 32 位十六进制 Trace ID。SDK 实际派发模型请求时传递 W3C `traceparent`，支持该头的供应商可据此对账。链路接口按资源所有者授权，只返回预定义元数据。过去没有采集的领取、派发或完成时间显示为未知。[W3C Trace Context](https://www.w3.org/TR/trace-context/#traceparent-header)

下载 `generation-kit.zip` 后，可以让本地 OpenTelemetry span 关联到同一个 Web Run。工具包通过结构和内容摘要校验后，本地执行器使用原有 manifest 中的 Run ID 关联父节点。准备失败或第几组校验失败都可以从本地日志定位。追踪目录与结果目录分开指定，调用链写在本机，Web 页面只显示服务端持有的记录。

```powershell
python main.py gen-kit --kit generation-kit.zip --generator gen.py --validator validate.py --out result --trace-dir traces
python main.py trace-job traces
python main.py trace-job traces --errors-only
```

## 归档和下载

批准正式规划后，打开 **制品目录与校验** 可以看到 `range.json` 和 `generation-kit-<运行 ID>.zip` 的大小和完整 SHA-256。第一次打开目录时，服务端根据已批准的方案和固定题面版本计算这两项。点击 **归档本版制品** 会先收到任务 ID，由归档 Worker 处理两个文件。重新打开工作台后，在目录中可查看最新任务。直接下载依然只登记所选文件。[RabbitMQ 异步归档配置](2026-11-27-Worker分队列与RabbitMQ选型.md)

| 操作 | API（基于 `/api/v1`） |
| --- | --- |
| 读 Ask 链 | `GET /conversations/{id}/ask/{turn_id}/trace` 或 `GET /conversations/{id}/messages/{assistant_seq}/trace` |
| 读 Run 链 | `GET /runs/{id}/trace` |
| 查看目录 | `GET /runs/{id}/artifacts` |
| 归档本版 | `POST /runs/{id}/artifacts/archive`，正文为 `{"plan_revision": 1}`，使用工作台现有的 Origin、CSRF 与幂等键，返回 HTTP 202 与任务 ID |
| 查归档状态 | `GET /runs/{id}/artifacts/archive/{job_id}`，目录的 `archive_job` 字段也返回该版本的最近任务 |
| 下载 | `GET /runs/{id}/range.json` 或 `GET /runs/{id}/generation-kit.zip` |

每个“运行、方案版本、文件种类”只保存一条不可变记录。默认由 PostgreSQL 保存摘要和文件字节。启用 MinIO 后，新归档的字节写入私有桶，PostgreSQL 继续保存索引。已归档的文件按记录中的后端读取，因此可以在运行期间逐步启用 MinIO。导出上限为每个文件 4 MiB。工具包包含该版本的标程，只有任务所有者能经同源下载接口读取。浏览器不会拿到桶凭据。个人记忆、对话和本机生成的 `result/data.zip` 继续保存在各自原有的位置。

服务端读取时按字节数和 SHA-256 校验，通过后返回文件，并在响应中提供 `X-Content-SHA256` 和相同摘要的强 ETag。可以在 PowerShell 中对下载的工具包执行 `Get-FileHash -Algorithm SHA256 <文件名>` 并与目录核对。

## 启用私有 MinIO

1. 准备一个专用私有桶和应用身份。应用需要桶上的 `s3:GetBucketLocation`，以及 `artifacts/v1/` 下的 `s3:GetObject` 和 `s3:PutObject`。桶策略还须允许对该范围内不存在的对象得到明确的缺失结果。可用应用身份试读一个尚不存在的归档键，核对服务返回 `NoSuchKey`。创建桶和分配策略由部署方完成。
2. 安装可选依赖并升级已有 PostgreSQL。以下命令在仓库根目录运行。

   ```powershell
   python -m pip install -e ".[web,minio]"
   python -m alembic -c alembic-web.ini upgrade head
   npm --prefix frontend run build
   ```

3. 给 Web API 进程注入下表配置并重启。Worker 使用更新后的代码和数据库结构。所有 API 实例应指向同一套存储。只使用 PostgreSQL 的部署可继续使用 `.[web]`。

   | 环境变量 | 值 |
   | --- | --- |
   | `GET_DATA_WEB_MINIO_ENDPOINT` | 管理员指定的 API 主机名和可选端口，如 `files.internal:9000` |
   | `GET_DATA_WEB_MINIO_BUCKET` | 已存在的私有桶名 |
   | `GET_DATA_WEB_MINIO_ACCESS_KEY` | 从部署环境的密钥管理服务注入 |
   | `GET_DATA_WEB_MINIO_SECRET_KEY` | 与该应用身份配套的密钥 |
   | `GET_DATA_WEB_MINIO_SECURE` | 默认 `true`，校验证书。仅在本机回环 HTTP 测试中设置为 `false` |

适配器使用 MinIO Python SDK，按进程复用连接池。对象键由服务端用所有者、运行、方案版本、内容摘要和文件种类构造。备份或迁移时，需同时保存数据库索引和桶对象，更换桶前要按原键复制并校验已有内容。[MinIO Python SDK](https://github.com/minio/minio-py)

## 故障与恢复

- **并发归档。** 同一方案首次归档时锁定该版方案，文件与摘要校验通过后才提交索引。其他运行和已归档文件的读取可继续执行。
- **归档中断。** 批量操作中途失败，数据库会一并回滚目录和幂等回执。桶里可能留下已上传的内容寻址对象；重试会先读取并校验已有对象，内容匹配即可复用。
- **存储不可用或内容损坏。** 下载分别返回 `ARTIFACT_UNAVAILABLE` 或 `ARTIFACT_INTEGRITY_ERROR`。可按索引中的对象键规则和 SHA-256 从备份恢复原始字节。切换数据库存储配置不会改变已归档 MinIO 文件的读取位置。
- **迁移。** `0010_execution_trace` 增加 Web 请求和 Worker 的采集字段。`0011_run_artifacts` 新增不可变的制品目录。`0012_run_ask_sources` 保存用户采用的 Ask 与 Plan 的来源关联。已有归档或来源数据时，对应迁移会阻止直接删除这些表的降级操作。

## 联调记录

本次用 PostgreSQL 16.2、MinIO Python SDK 7.2.20、回环地址上独立的私有 MinIO 和 Chromium 完成联调，模型使用可控的本地替身。

- 迁移至 `0012` 后完整 Python 回归通过 582 项，前端类型检查、生产构建和 20 项前端测试通过。桌面与手机宽度均覆盖采用来源、回看调用链及归档操作。
- 经实际 API 完成澄清、授权和方案审批后，在浏览器点击归档。该次运行展示 21 个链路节点，包含两个归档节点。两份文件的浏览器下载字节、下载头、目录摘要和归档节点摘要一致。独立 SDK 读取桶内 ZIP 后，也能核对标程及方案文件。PostgreSQL 中两条索引的文件内容列均为空。
- 同一版方案并发首次下载和批量归档，最终只登记两份文件。重放同一个幂等键返回同一回执，其他账号和管理员访问该运行文件均得到 404。
- 用私有桶实测匿名读取被拒、对象缺失、截断和等长篡改。另用故障替身模拟第二份写入失败，确认整个数据库事务回滚，使用原幂等键可恢复。

回归使用项目现有的 `GET_DATA_WEB_TEST_DATABASE_URL` 指向专用测试库。要让同一组 API 断言实际读写测试桶，可独立设置 `GET_DATA_WEB_TEST_MINIO_ENDPOINT`、`_BUCKET`、`_ACCESS_KEY`、`_SECRET_KEY` 及 `_SECURE`（均以 `GET_DATA_WEB_TEST_MINIO` 开头），运行以下命令。测试使用合成材料，会在指定测试桶内生成对象。

```powershell
python -m pytest tests/test_web_artifacts.py tests/test_artifact_objects.py tests/test_web_execution_trace.py
```
