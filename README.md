# ACM 出数据工具 —— 使用说明

把一道算法题的**标程、题面、输入描述、输出描述**填进去，程序会自动生成测试数据（`1.in` / `1.out` …），并打包成 zip 下载。

适合：出题人、助教、需要批量造数据的同学。  
日常推荐用 Web 工作台规划方案，再在本机用 CLI 生成数据。

**Web 平台开发中。** 工作台支持逐阶段确认演练和真实方案规划。批准方案后，可导出 `range.json` 或本地生成工具包。准备好本题的生成器和输入校验器后，在可信本机运行以下命令即可生成 `result/data.zip` 和逐组校验报告。将 `--kit` 换成实际下载的文件路径。[工作台联调与验收](docs/对话式造数据平台-Web底座.md)

```powershell
python main.py gen-kit --kit generation-kit.zip --generator gen.py --validator validate.py --out result
```

本次新增的下载接口、本机执行规则、数据库迁移修复和测试结果见 [2026-11-26 变更记录](docs/2026-11-26-Web方案导出与本机造数.md)。

Web 工作台支持左侧查看题目、右侧流式对话。在 Ask 里可以点选澄清答案，也可以自己填写。有多种造数方案时，选中一个方向，点击 **采用所选方向**，即可在 Plan 中编辑目标。[Ask → Plan 界面与使用记录](docs/2026-11-27-Web工作台Ask-Plan.md)

左侧 **工作区上下文** 可以按会话和题面版本保存约定。提问前，展开 **本次上下文**，选择便笺和历史问答，预览本次会发给模型的资料。进入 Plan 后可把便笺加入规划目标并继续编辑。[工作区上下文使用与升级说明](docs/2026-11-27-Web工作区上下文.md)

长对话先显示最近 40 条，向上翻页时保留阅读位置。Ask 等待回复时可以起草下一问，网络恢复后继续接收本轮剩余正文。[断线续传与对话性能实测](docs/2026-11-27-Web工作台Ask-Plan.md#长对话断线和连续输入)

Web 用户可在 **模型设置** 填写兼容 OpenAI 的服务地址和 API Key，从服务返回的列表选择模型，并在 **我的用量** 查看 Ask 和 Plan 的 Token 数。管理员可以开通、停用普通账号并按人查看累计用量。[账号、模型配置与部署说明](docs/2026-11-27-Web账号与模型用量.md)

**长期记忆**保存可跨题目使用的个人偏好、历史做法和业务知识。在工作区可以挑选条目、检索出题指南并把原文引用加入便笺。Ask 回复和已调用模型的 Plan 支持查阅模型配置、提示词版本和指南出处。内网部署支持租户管理员、只读服务账号、模型出口名单、运行指标和离线评测。[Agent 工程能力对齐与部署](docs/2026-11-27-Agent工程对齐.md)

API 和 Worker 可共用 Redis 缓存最近的 Ask 历史、已选工作区便笺和个人长期记忆正文。PostgreSQL 继续管理账号权限、当前版本和遗忘操作。设置 `GET_DATA_WEB_REDIS_URL` 即可启用，默认缓存 5 分钟。[Redis 上下文与记忆缓存配置](docs/2026-11-27-Redis上下文与记忆缓存.md)

Ask 和 Plan 从 PostgreSQL 领取任务，可通过 Worker 的 `--queue ask` 和 `--queue plan` 分别部署。用 `python -m server.web.metrics --queues` 查看积压及领取等待 P95。**归档 / 生成 Outbox** 推荐 `python -m server.web.dispatch_worker publish` 统一投递，再分别 `archive_worker consume` / `generation_worker consume`；工作台可查看排队与结果。[Worker 部署、队列指标与异步归档配置](docs/2026-11-27-Worker分队列与RabbitMQ选型.md)

范围规划、Agent 工具调用、自检与 CLI 批跑的改动及复验命令见[造数提示词与 Agent 执行循环](docs/2026-11-26-造数提示词与Agent执行循环.md)。

CLI 批量造数的内存占用、旧 Python 生成器提速实测及复测方法见[批量造数性能优化记录](docs/2026-11-27-批量造数性能优化.md)。

本地任务会将各阶段、模型请求、工具和测例的调用关系写入任务目录，可用 `python main.py trace-job jobs/<job_id>` 查看。[调用链使用与变更记录](docs/2026-11-27-OpenTelemetry调用链.md)

在工作台展开 **查看调用链** 可定位排队、审批、Worker 尝试和模型派发。已批准方案的 **制品目录与校验** 显示文件大小、SHA-256 和归档位置。小型导出文件默认存 PostgreSQL，也可接入私有 MinIO。本机执行下载的工具包时加上 `--trace-dir traces`，即可按同一个 Trace ID 追到逐组造数。[调用链、文件归档与 MinIO 配置](docs/2026-11-27-Agent调用链与MinIO文件管理.md)

---

## 一、你需要提前准备什么

在开始之前，请确认电脑上有这三样：

| 需要什么 | 干什么用 | 怎么检查 |
| --- | --- | --- |
| **Python 3.10 或更高** | 运行本软件 | 打开「命令提示符」或 PowerShell，输入 `python --version` |
| **g++ 编译器** | 编译标程和数据生成器 | 输入 `g++ --version`，能显示版本号即可 |
| **大模型 API Key** | 让 AI 帮你写生成器 | 需要自己去 DeepSeek / 通义 / OpenAI 等平台申请 |

### Windows 上没有 g++ 怎么办？

任选一种安装即可：

1. 安装 [MinGW-w64](https://www.mingw-w64.org/) 或 [MSYS2](https://www.msys2.org/)，并把 `g++.exe` 所在目录加入系统 PATH
2. 或安装 Visual Studio，并勾选「使用 C++ 的桌面开发」（本项目默认调用的是 `g++` 命令）

装好后**重新打开**终端，再执行一次 `g++ --version` 确认成功。

---

## 二、安装（只需做一次）

### 方式 A：一键脚本（推荐）

1. 把本项目解压到任意目录
2. **Windows**：在项目目录打开终端执行：

```powershell
cd F:\py_project\get_data
python setup.py
```

也可：`python scripts/bootstrap_env.py`（与 `setup.py` 相同逻辑）。

按提示选择大模型供应商、填写 API Key；是否启用 Embedding（不用可跳过）。  
脚本会生成 `.env`（已有文件可保留）、创建或复用 `.venv`，从 `pyproject.toml` 一次性安装项目与依赖，最后执行 `pip check`。默认使用清华镜像，失败后回退官方 PyPI；保留 pip 下载缓存，已满足的依赖不重复升级。

只想下载/安装依赖，不填写 API Key、不修改 `.env`：

```powershell
python setup.py --deps-only
# 只装运行依赖，不装 pytest
python setup.py --deps-only --runtime-only
# 使用官方源（也支持 PIP_INDEX_URL 环境变量；自定义源不会自动回退）
python setup.py --deps-only --index-url https://pypi.org/simple
# 网络较慢时调整超时；--no-fallback 可禁止镜像切源
python setup.py --deps-only --timeout 60 --retries 3 --no-fallback
# 需要时才主动升级已安装依赖
python setup.py --deps-only --upgrade
```

可从其它目录通过脚本的绝对路径执行，安装目标始终是本项目的 `.venv`。不关闭 TLS 校验，也不修改全局 pip 配置。

3. 用 **PyCharm** 打开项目文件夹 → 解释器选 `.venv` → 用 `python main.py …`，或按文档启动 Web 工作台。

### 方式 B：手动安装

1. 把本项目解压到任意目录，例如：`F:\py_project\get_data`
2. 打开 PowerShell / 命令提示符，进入该目录：

```powershell
cd F:\py_project\get_data
```

3. 创建并激活虚拟环境：

```powershell
python -m venv .venv
.\.venv\Scripts\activate
```

成功后，命令行前面会出现 `(.venv)`。

4. 安装依赖（推荐 editable，与 `pyproject.toml` 对齐）：

```powershell
pip install -e ".[dev]" -i https://pypi.tuna.tsinghua.edu.cn/simple --no-build-isolation
```

若只想按列表装依赖、暂不装包：

```powershell
pip install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple
```

> `requirements.txt` 与 `pyproject.toml` 中的依赖列表保持同步；**以 `pyproject.toml` 为准**。  
> editable 安装后，可直接 `import agent` / `import runners`，不必再改 `PYTHONPATH`。

---

## 三、配置 API Key（最重要）

1. 在项目根目录找到文件 `.env.example`
2. **复制一份**，改名为 `.env`（注意：前面有个点，没有 `.txt` 后缀）

```powershell
copy .env.example .env
```

3. 用记事本或 VS Code 打开 `.env`，填入你的 Key。

启动前可自检：

```powershell
python main.py check-config
```

### 最常见配置示例（推荐国内）

**聊天用 DeepSeek，向量（RAG）用通义千问：**

```env
# 聊天模型
LLM_API_KEY=你的DeepSeek密钥
LLM_BASE_URL=https://api.deepseek.com/v1
LLM_MODEL=deepseek-chat
# 可选：单次输出上限（默认 16384），减轻 write_gen 工具参数被截断
# LLM_MAX_TOKENS=16384

# Embedding（和聊天分开时再填）
EMBEDDING_API_KEY=你的通义密钥
EMBEDDING_BASE_URL=https://dashscope.aliyuncs.com/compatible-mode/v1
LLM_EMBEDDING_MODEL=text-embedding-v3

# 服务器（一般不用改）
SERVER_HOST=127.0.0.1
SERVER_PORT=8000
```

**如果聊天和 Embedding 用同一家服务**，只需填 `LLM_API_KEY`、`LLM_BASE_URL`、`LLM_MODEL`、`LLM_EMBEDDING_MODEL`，`EMBEDDING_*` 可以留空。

其它常用可选项（详见 `.env.example`）：

| 变量 | 作用 |
| --- | --- |
| `LLM_MAX_TOTAL_TOKENS` | 单次任务累计 token 上限；`0` 表示不限制 |
| `LLM_RETRY_MAX` 等 | 429 / 5xx 指数退避重试 |
| `JOB_RETENTION_DAYS` / `JOB_MAX_KEEP` | `jobs/` 磁盘清理策略 |

> 安全提醒：`.env` 里有密钥，**不要发给别人，也不要上传到 GitHub**。发给别人时只发 `.env.example`。

---

## 四、启动软件

以后每次使用，按下面做：

1. 打开终端，进入项目目录，激活虚拟环境：

```powershell
cd F:\py_project\get_data
.\.venv\Scripts\activate
```

2. 任选一种方式：

**CLI（本机造数）**

```powershell
python main.py check-config
python main.py gen --problem problems/example --out out --zip data.zip
# 或使用 Web 导出的工具包：
python main.py gen-kit --kit generation-kit.zip --generator gen.py --validator validate.py --out result
```

**Web 工作台（Ask / Plan）**

需先准备 PostgreSQL，再按 [Web 底座文档](docs/对话式造数据平台-Web底座.md#本地准备可延后) 启动 API、Worker 与前端。

旧版 HTTP API（兼容）仍可用：

```powershell
python -m server
# 或
python -m uvicorn server.app:app --host 127.0.0.1 --port 8000
```

---

## 五、出一套数据（完整流程）

推荐路径：Web 工作台澄清并批准方案 → 下载 `generation-kit` → 本机 `gen-kit` 出 zip。  
也可用 CLI 对已有题目目录直接跑流水线（见「七、命令行与运维」）。

下面按题目资料字段说明输入内容（标程 / 题面 / 输入输出 / 数据方案）。

### 1. 标程

- **语言**：选 `cpp` 或 `python`（和你的标程一致）
- **题型**：不会选就留「自动」。点「生成方案」时由 Range Agent **一并**写入 `range.json.problem_type`（可写一个或多个，如 `graph, matrix`），并回填界面。可选类型包括：
  - 基础：`array` / `tree` / `graph` / `string` / `number_theory` / `multi_test`
  - 扩展：`geometry` / `dp` / `matrix` / `range_query` / `weighted_tree` / `weighted_graph` / `interactive` / `permutation`
  - 多类型时，Coder 会合并对应题型提示词模块
- 把**能正确通过样例的标程代码**完整粘贴进去

标程非常重要：后面生成的输入会丢给标程跑，才能得到 `.out` 答案。

树 / 图 / 几何 / 带权结构题会自动使用 **ACM-generator**（`generator.h`，基于 testlib），方便生成链、菊花、二分图、DAG、凸包等；Agent 仍须遵守本项目的 `--seed` / `--type` / `--index` / `--count` 契约。树/图正确写法是 `t.gen(); cout << t`（或 `for (auto &e : t.edges())`）；`get_edges()` / `t.shuffle()` 写错会编译失败。

### 2. 题面

粘贴题目描述（可以含 Markdown / HTML / LaTeX）。

排版可选：

- 各 Tab 上的 **「美化」**：只美化当前字段，弹窗预览后可「保留」或「不保留」
- 顶部工具栏 **「一键美化」**：同时美化题面、输入描述、输出描述，**直接写回编辑区，无需确认**

### 3. 输入描述

写输入格式与变量范围，例如：

```text
第一行一个整数 T (1 <= T <= 10)
每组数据：第一行 n (1 <= n <= 1e5)，第二行 n 个整数 a_i (1 <= a_i <= 1e9)
保证所有测试点 sum n <= 1e5
```

写得越清楚，生成的数据越靠谱。同样可用「美化」或顶部「一键美化」。

### 4. 输出描述（可选，但推荐填）

写输出格式、多解规则等，例如：

```text
输出一行一个整数，表示答案。
若有多解，输出任意一组即可。
```

如果题目答案不唯一、需要 **Special Judge**，这里务必写清楚判定规则。

### 5. 数据方案（可选）

「数据方案」对应后端的 `range.json`（测例组数、变量上下界、边界类型名等）。

- 可点 **「用大模型生成方案」**，先预览再提交；提交时会带上该方案并**跳过写 range**
- 也可以跳过本页，直接提交：后端会先跑一轮 Range Agent 写出 `range.json`，再写 `gen` / `validator`

**何时算「已有方案」？**

- 提交体里带了合法的 `range_json`（`count > 0` 且 `constraints` 非空），并通过结构校验

### 6. 提交生成

1. 若题目需要特殊评测，勾选 **Special Judge**
2. 可选 **内置 Checker**：`lcmp`（按行比 token）/ `wcmp`（按词）/ `rcmp4|6|9`（浮点）/ `yesno`
   - 未开 Special Judge 时选中，也会额外打包一份标准比较器，方便上传 OJ
   - 开了 Special Judge 时，会优先让 AI 用该内置比较器，而不是手写 checker
3. 点 **「提交生成」**（快捷键 `Ctrl+Enter`）
4. 下方「过程日志」会滚动显示进度，大致为：

```text
准备标程
  →（可选）同题复用历史产物
  →（若无方案）Range Agent 写 range.json
  → Plan 写 gen_plan.md
  → Coder 写 gen / validator
  → 自检 → 批量生成 → 打包
```

5. 成功后：
   - **下载 zip**：仅测例 `1.in` / `1.out` …
   - **下载源码**：`gen.cpp` / `validator.cpp` / `range.json` 等，方便二次修改
   - **下载 checker**（若有）：special judge 或内置比较器

耐心等待：一次完整生成通常要几分钟，取决于模型和题目复杂度。树 / 图若用了 `generator.h`，单次编译可能稍慢（约十余秒），属正常现象。

任务运行中与结束后，状态栏会显示**耗时**与 **token 用量**（prompt / completion / total，以及调用次数）；过程日志末尾也会有一行 `【统计】`。

### 同题复用（自动）

提交时会尝试复用 `jobs/` 里的同题历史（题面原文 SHA256 + 标程原文 SHA256 + 语言三者一致）：

1. **成功任务**：扫描最近约 **10** 个带 `data.zip` 的成功 job；命中可直接复用测例包，少跑整条流水线  
2. **失败/取消上下文**：扫描最近约 **3** 个带 `failure_context.json` 的任务；命中可复制已有产物（如 `range.json`）并续跑  

注意：

- 只比对原文指纹，不看语义；题面或标程改一个字就不算同题
- 日志里的「最近 10 个成功任务中未找到同题 data.zip」属于第 1 类检查
- 因此：即使本次没提供数据方案，也可能因第 2 类复用而跳过写 range

---

## 六、下载到的文件里有什么

### 测例 zip（「下载 zip」）

扁平结构，只含：

- `1.in` / `1.out`、`2.in` / `2.out` …

适合直接丢给评测机。

### 源码包（「下载源码」）

通常包含：

- `range.json`、`gen.cpp`、`validator.cpp`
- 若有：`checker.cpp`、标程源码
- `testlib.h` / `generator.h`（从公共 `sandbox/` 打入，运行时 job 目录不再落盘这两份头文件）

方便你本地改生成器再造数据。

### checker zip（「下载 checker」）

Special Judge 或内置比较器产物（`checker.cpp` / 可执行文件 / `testlib.h`）。

---

## 七、命令行与运维

根目录 `main.py` 是 **CLI 入口**。必须带子命令，例如：

```powershell
python main.py check-config
```

若只执行 `python main.py`（无子命令），会报 `the following arguments are required: cmd`，属正常提示。

常用命令：

```powershell
# 校验 .env / LLM 等配置是否可读
python main.py check-config

# 清理过期 jobs/（默认保留天数读 JOB_RETENTION_DAYS）
python main.py clean-jobs --keep-days 30
python main.py clean-jobs --max-keep 50 --dry-run

# 汇总 agent_trace.jsonl：工具失败率 / 题型 token / nudge 空转
python main.py analyze-traces
python main.py analyze-traces --jobs-dir jobs --top 20
python main.py analyze-traces --json > trace_report.json

# 查看一项任务中的调用耗时和失败位置（替换为实际任务目录）
python main.py trace-job jobs/<job_id>
python main.py trace-job jobs/<job_id> --errors-only

# 对已有 range.json 的题目目录跑 CLI 流水线（开发用）
python main.py gen --problem problems/example --out out --zip data.zip

# Agent 小 demo（需已配置 LLM）
python main.py demo
```

日常出数据用 Web 工作台规划，或直接用上面的 CLI。

跑单元测试（不依赖真 LLM）：

```powershell
python -m pytest
```

安装后也可使用入口脚本（若已 `pip install -e .`）：

- `get-data` → 等同 `python main.py …`

---

## 八、项目结构（开发向）

```text
get_data/
├── frontend/            # Web 工作台（Vue）
├── server/              # FastAPI：旧 HTTP + server/web 工作台 API
├── runners/             # 出题任务编排（run_job → 各阶段）← 编排逻辑以这里为准
├── agent/               # LLM Agent 循环、tools、prompts/
├── pipeline/            # 批跑 gen → 打包 zip（不调 LLM）
├── storage/             # 题库 / Job 持久化
├── knowledge/           # few-shot / RAG / 结构提示 / guides
├── config/              # pydantic-settings 启动校验
├── sandbox/             # testlib.h、generator.h、内置 checker
├── utils/               # markup 等
├── docs/                # 设计/变更说明等文档（可纳入 git）
│                        # 例：docs/llm-agent-pipeline.md（大模型流水线与分支策略）
├── tests/               # pytest
├── scripts/             # bootstrap_env.py 一键初始化
├── migrations/          # Web 库 Alembic 迁移
├── shots/               # 题型 few-shot 文本
├── packaging/           # Windows 安装包脚本
├── data/                # RAG 语料等共享数据
├── problems/example/    # CLI 冒烟用示例题（其余 problems/ 仅本地）
├── jobs/                # 运行时任务目录（勿提交密钥与大体量产物）
├── .cache/              # 本地缓存（已 gitignore）
├── main.py              # CLI（必须带子命令）
├── setup.py             # 交互初始化（非 setuptools 打包脚本）
├── pyproject.toml       # 包元数据、依赖、pytest、入口脚本
├── requirements.txt     # 依赖列表镜像
└── .env.example         # 环境变量模板
```

依赖方向概览：

```text
main / server(HTTP|web)
        ↓
   runners  →  agent + pipeline
        ↓
   storage / knowledge / config
```

导入约定（请优先用正式包，勿再增加根目录兼容文件）：

| 用途 | 正确 import |
| --- | --- |
| 题库 / 会话 / jobs 目录常量 | `storage.problem_store` / `storage.job_store` |
| 任务编排 | `runners.*` |
| few-shot / RAG | `knowledge.*` |

说明：

- `server/job_store.py`、`server/few_shots*.py`、`server/runners/*` 等仍可能是薄兼容层，新代码请直接 import 上表路径
- 根目录已不再提供 `problem_store.py`；桌面 GUI 已移除

---

## 九、常见问题

### 1. 旧 HTTP API / Web 连不上

- CLI 造数不依赖本地 HTTP；直接跑 `python main.py …` 即可
- 若启动了 `python -m server`，确认 `.env` 里 `SERVER_PORT=8000` 未被占用
- Web 工作台按 [Web 底座文档](docs/对话式造数据平台-Web底座.md#本地准备可延后) 检查 PostgreSQL、API（8001）与前端（5173）

### 2. 提示找不到 g++ / 编译失败

- 终端执行 `g++ --version`，确认已安装并加入 PATH
- 改完 PATH 后要**重新打开**终端

### 3. 提示 API Key 无效 / 401 / 余额不足

- 检查 `.env` 是否保存、Key 是否复制完整（不要多空格、少字符）
- 检查 `LLM_BASE_URL` 是否和平台一致
- 到对应平台看账户余额与权限
- 可先跑 `python main.py check-config`

### 4. 生成到一半报 ERROR

- 看「过程日志」里的红色 / ERROR 信息
- 常见原因：题面与标程输入格式不一致、范围描述太含糊、标程本身有 bug
- 改完题面 / 标程 / 输入描述后重新「提交生成」
- 若上次失败留下了 `failure_context.json`，再次提交同题会自动复用部分产物并续跑

### 5. 日志写「未提供数据方案」，却又跳过了写 range？

多半是触发了**同题复用**，从旧 job 拷来了 `range.json`。  
若要强制重新规划 range：改一丁点题面或标程（使指纹变化），或先清空相关历史 `jobs/` 目录后再提交。

### 6. Special Judge / 内置 Checker 什么时候用？

- **Special Judge**：答案不唯一、或要按自定义规则判对错时勾选，并尽量填写「输出描述」
- **内置 Checker**：答案唯一时优先选 `lcmp` / `wcmp` / `rcmp*` / `yesno`，不必让 AI 手写比较器
- 浮点题用 `rcmp4`（1e-4）/ `rcmp6` / `rcmp9`；Yes/No 题用 `yesno`

### 7. 每次都要重新装依赖吗？

不用。装过一次后，每次只需：

```powershell
cd 项目目录
.\.venv\Scripts\activate
python main.py check-config
```

若拉取了新代码且依赖有变，再执行一次：

```powershell
pip install -e ".[dev]" -i https://pypi.tuna.tsinghua.edu.cn/simple --no-build-isolation
```

### 8. `import agent` / 测试报找不到模块？

确认已在项目根执行过 `pip install -e ".[dev]"`，或至少用 `python -m pytest`（`pyproject.toml` 已配置 `pythonpath = ["."]`）。

### 9. 裸跑 `python main.py` 报 `cmd` 必填？

正常。`main.py` 是 CLI，必须带子命令（见「七、命令行与运维」）。Web 工作台见上文「四、启动软件」。

---

## 十、给别人发这个项目时注意

请打包 / 分享这些：

- `agent/`、`server/`、`runners/`、`pipeline/`、`storage/`、`knowledge/`、`frontend/`、`utils/`、`config/`、`sandbox/`（含 `testlib.h`、`generator.h`、内置 checker 源码）、`data/`、`docs/`、`tests/`、`scripts/`、`migrations/`、`shots/`、`packaging/`、`problems/example/`
- `main.py`、`pyproject.toml`、`requirements.txt`、`.env.example`、`.gitignore`、`README.md`、`setup.py`（或 `scripts/bootstrap_env.py`）、`setup.bat`

其中 **`data/few_shots_rag_corpus.json`** 是 RAG few-shot 语料（含历史优质范例与向量）。  
别人拿到后首次运行会自动加载，有助于提高生成准确性。你本地成功出题后，语料会同步写回这个文件，记得一并提交 / 打包。

**不要分享：**

- `.env`（含你的密钥）
- `.venv/`（对方自己装）
- `jobs/`、`.cache/`（本地运行副本；种子在 `data/` 里已够用）

对方按本文「二、安装」和「三、配置」操作即可。

> 提示：若对方 `.env` 里的 `LLM_EMBEDDING_MODEL` 与语料生成时不一致，程序会自动按新模型重算向量，不影响使用（首次可能多花一点 embedding 费用）。

---

## 十一、一句话流程（速查）

```text
装 Python + g++
  → python setup.py（或双击 setup.bat）填 API、装依赖
  → CLI：python main.py gen / gen-kit …
  → 或启动 Web 工作台：Ask → Plan → 导出 kit → 本机 gen-kit
```

遇到卡住的步骤，把终端或工作台里的报错原文发给会用的同学，通常都能很快定位。
